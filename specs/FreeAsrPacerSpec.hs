module Main
  ( Stage(..), AsrFailureClass(..), LastStatus(..)
  , PaceConfig(..), ProviderState(..), PacerOutcome(..), RawObs(..)
  , isThrottleSignal, classifyObs, queryBackoffMs, normalizeState, stepProvider
  , main
  ) where

import Data.List (intercalate, nub, sort)
import System.Environment (getArgs)
import System.Exit (exitFailure)

data Stage = StageAdmission | StageUpload | StageCreate | StagePoll
  deriving (Eq, Show, Read)

data AsrFailureClass
  = ClsOk | ClsPollThrottledInPlace | ClsProviderThrottled
  | ClsTaskRetryable | ClsProviderError | ClsBudgetExhausted | ClsLocalHandoff
  deriving (Eq, Show, Read)

data LastStatus = StInit | StOk | StRateLimited | StError
  deriving (Eq, Show, Read)

data PaceConfig = PaceConfig
  { cfgMinIntervalMs :: !Int
  , cfgCooldownMs    :: !Int
  , cfgDownAfter     :: !Int
  , cfgMaxCallers    :: !Int
  , cfgMaxQueryRl    :: !Int
  } deriving (Eq, Show)

data ProviderState = ProviderState
  { psNotBeforeMs :: !Int
  , psLast        :: !LastStatus
  , psFailed      :: !Int
  , psFailedBy    :: ![String]
  , psDownUntilMs :: !Int
  , psRlSeq       :: !Int
  , psDownSeq     :: !Int
  } deriving (Eq, Show)

data PacerOutcome
  = OutOk | OutProviderDown !Int !Int | OutCoolingRateLimit !Int !Int
  | OutRateLimited !Int | OutProviderError | OutLocalFault
  deriving (Eq, Show)

data RawObs = RawObs
  { obsOk            :: !Bool
  , obsLocalInvalid  :: !Bool
  , obsBudgetExpired :: !Bool
  , obsStage         :: !Stage
  , obsHttpCode      :: !(Maybe Int)
  , obsApiRet        :: !(Maybe Int)
  , obsRateLimitMsg  :: !Bool
  , obsPollRlStreak  :: !Int
  , obsTaskState3    :: !Bool
  , obsTaskAttempt   :: !Int
  , obsTaskMaxTries  :: !Int
  , obsHttpAttempt   :: !Int
  , obsHttpMaxTries  :: !Int
  } deriving (Eq, Show)

isThrottleSignal :: RawObs -> Bool
isThrottleSignal o =
  (obsHttpCode o `elem` [Just 412, Just 429])
  || (obsApiRet o `elem` [Just (-509), Just 3100])
  || obsRateLimitMsg o

classifyObs :: Int -> RawObs -> AsrFailureClass
classifyObs maxQueryRl o
  | obsOk o            = ClsOk
  | obsLocalInvalid o  = ClsLocalHandoff
  | obsBudgetExpired o = ClsBudgetExhausted
  | isThrottleSignal o =
      if obsStage o == StagePoll && obsPollRlStreak o <= maxQueryRl
        then ClsPollThrottledInPlace else ClsProviderThrottled
  | (obsTaskState3 o && obsTaskAttempt o < obsTaskMaxTries o)
    || (maybe False (`elem` [500, 502, 503, 504]) (obsHttpCode o) && obsHttpAttempt o < obsHttpMaxTries o)
      = ClsTaskRetryable
  | otherwise = ClsProviderError

queryBackoffMs :: Int -> Int
queryBackoffMs k
  | k <= 1    = 2000
  | k == 2    = 4000
  | otherwise = 8000

normalizeState :: Int -> ProviderState -> ProviderState
normalizeState maxCallers s =
  let fb0 = reverse . take maxCallers . reverse . sort . nub $ filter (not . null) (psFailedBy s)
      f0  = max 0 (psFailed s)
      rl0 = max 0 (psRlSeq s)
      ds0 = max 0 (psDownSeq s)
      nb0 = max 0 (psNotBeforeMs s)
      du0 = max 0 (psDownUntilMs s)
  in case psLast s of
       StOk -> ProviderState nb0 StOk 0 [] 0 rl0 ds0
       StRateLimited ->
         let (f, fb) = if null fb0 || f0 == 0 then (0, []) else (max f0 (length fb0), fb0)
         in ProviderState nb0 StRateLimited f fb 0 rl0 ds0
       _ ->
         let (f, fb) = if null fb0 || f0 == 0 then (0, []) else (max f0 (length fb0), fb0)
         in ProviderState nb0 (psLast s) f fb (if length fb < 2 then 0 else du0) rl0 ds0

stepProvider :: PaceConfig -> ProviderState -> AsrFailureClass -> String -> Int -> (ProviderState, PacerOutcome)
stepProvider cfg rawState ev caller nowMs =
  let s = normalizeState (cfgMaxCallers cfg) rawState
  in if nowMs < psDownUntilMs s
       then (s, OutProviderDown (psDownUntilMs s - nowMs) (psDownSeq s))
       else
         let sAct = if psDownUntilMs s > 0 then s { psDownUntilMs = 0 } else s
         in case ev of
              ClsOk ->
                (ProviderState (nowMs + cfgMinIntervalMs cfg) StOk 0 [] 0 (psRlSeq sAct) (psDownSeq sAct), OutOk)
              ClsProviderThrottled ->
                let rl' = psRlSeq sAct + 1
                in (sAct { psNotBeforeMs = max (psNotBeforeMs sAct) (nowMs + cfgCooldownMs cfg)
                         , psLast = StRateLimited
                         , psDownUntilMs = 0
                         , psRlSeq = rl' }, OutRateLimited rl')
              ClsLocalHandoff -> (sAct, OutLocalFault)
              ClsBudgetExhausted ->
                (sAct { psNotBeforeMs = max (psNotBeforeMs sAct) (nowMs + cfgMinIntervalMs cfg)
                      , psLast = StError
                      , psDownUntilMs = 0 }, OutProviderError)
              _ ->
                let fb'  = reverse . take (cfgMaxCallers cfg) . reverse . sort . nub $
                             if null caller then psFailedBy sAct else caller : psFailedBy sAct
                    f'   = if null fb' then 0 else psFailed sAct + 1
                    down = cfgDownAfter cfg > 0 && f' >= cfgDownAfter cfg && length fb' >= 2
                in (ProviderState (nowMs + cfgMinIntervalMs cfg) StError f' fb'
                      (if down then nowMs + cfgCooldownMs cfg else 0)
                      (psRlSeq sAct)
                      (if down then psDownSeq sAct + 1 else psDownSeq sAct), OutProviderError)


splitOn :: Char -> String -> [String]
splitOn _ "" = [""]
splitOn sep str =
  case break (== sep) str of
    (chunk, [])     -> [chunk]
    (chunk, _:rest) -> chunk : splitOn sep rest

parseLast :: String -> LastStatus
parseLast "OK"           = StOk
parseLast "RATE_LIMITED" = StRateLimited
parseLast "ERROR"        = StError
parseLast _              = StInit

showLast :: LastStatus -> String
showLast StInit        = "INIT"
showLast StOk          = "OK"
showLast StRateLimited = "RATE_LIMITED"
showLast StError       = "ERROR"

parseEv :: String -> AsrFailureClass
parseEv "OK"                    = ClsOk
parseEv "POLL_THROTTLED_INPLACE"= ClsPollThrottledInPlace
parseEv "PROVIDER_THROTTLED"    = ClsProviderThrottled
parseEv "TASK_RETRYABLE"        = ClsTaskRetryable
parseEv "BUDGET_EXHAUSTED"      = ClsBudgetExhausted
parseEv "LOCAL_HANDOFF"         = ClsLocalHandoff
parseEv _                       = ClsProviderError

showOut :: PacerOutcome -> String
showOut OutOk                   = "OK"
showOut (OutProviderDown _ _)   = "PROVIDER_DOWN"
showOut (OutCoolingRateLimit _ _) = "COOLING_RATE_LIMIT"
showOut (OutRateLimited _)      = "RATE_LIMITED"
showOut OutProviderError        = "PROVIDER_ERROR"
showOut OutLocalFault           = "LOCAL_FAULT"

runOracleLine :: String -> String
runOracleLine line =
  case splitOn '\t' line of
    [nbS, lastS, fS, fbS, duS, rlS, dsS, evS, caller, nowS, minS, cdS, daS] ->
      let fb = if null fbS then [] else splitOn ',' fbS
          st = ProviderState (read nbS) (parseLast lastS) (read fS) fb (read duS) (read rlS) (read dsS)
          cfg = PaceConfig (read minS) (read cdS) (read daS) 8 5
          (s', out) = stepProvider cfg st (parseEv evS) caller (read nowS)
      in intercalate "\t"
           [ show (psNotBeforeMs s')
           , showLast (psLast s')
           , show (psFailed s')
           , intercalate "," (psFailedBy s')
           , show (psDownUntilMs s')
           , show (psRlSeq s')
           , show (psDownSeq s')
           , showOut out
           ]
    _ -> "PARSE_ERROR"


main :: IO ()
main = do
  args <- getArgs
  case args of
    ["--oracle"] -> do
      raw <- getContents
      mapM_ (putStrLn . runOracleLine) (filter (not . null) (lines raw))
    _ -> do
      let cfg = PaceConfig 60000 900000 4 8 5
          dirty = ProviderState 100 StOk 5 ["a", "b"] 9999999 0 0
          clean = normalizeState 8 dirty
          (s1, o1) = stepProvider cfg clean ClsProviderThrottled "c1" 1000
          (s2, o2) = stepProvider cfg s1 ClsOk "c2" 902000
          (sEmpty, _) = stepProvider cfg clean ClsProviderError "" 2000
          (sBud, _) = stepProvider cfg s1 ClsBudgetExhausted "c1" 905000
          obs3100 = RawObs False False False StagePoll Nothing (Just 3100) True 1 False 0 4 0 4
          obsOver = obs3100 { obsPollRlStreak = 6 }
          ok = (normalizeState 8 clean == clean)
            && (normalizeState 8 sEmpty == sEmpty && psFailed sEmpty == 0 && null (psFailedBy sEmpty))
            && (psLast sBud == StError && psDownUntilMs sBud == 0)
            && (psFailed clean == 0 && null (psFailedBy clean) && psDownUntilMs clean == 0)
            && (o1 == OutRateLimited 1 && psRlSeq s1 == 1 && psDownUntilMs s1 == 0)
            && (o2 == OutOk && psLast s2 == StOk && psFailed s2 == 0)
            && (classifyObs 5 obs3100 == ClsPollThrottledInPlace)
            && (classifyObs 5 obsOver == ClsProviderThrottled)
            && (map queryBackoffMs [1..5] == [2000, 4000, 8000, 8000, 8000])
      if ok then putStrLn "FREE_ASR_PACER_SPEC_OK" else exitFailure
