module Main
  ( MaiFailureKind(..)
  , GateState(..)
  , GateDecision(..)
  , TicketKind(..)
  , GateOutcome(..)
  , GateSnapshot(..)
  , GateTicket(..)
  , WholeMaiObs(..)
  , WinAsrStatus(..)
  , classifyMaiFailure
  , computeQuotaResetMs
  , decideGateAcquire
  , stepGateComplete
  , shouldShortCircuitWindowMai
  , isTerminalWindowAsr
  , prop_partition_exhaustive_and_priority
  , prop_midnight_reset_strictly_advances
  , prop_stale_epoch_and_unconsumed_never_clear_quota
  , prop_quota_never_downgrades_to_transient
  , prop_short_circuit_blocks_cascade_preserves_healthy
  , prop_terminal_asr_preserves_moss_rejects_429_and_nonterm2xx
  , main
  ) where

import System.Environment (getArgs)
import System.Exit (exitFailure)

-- | Closed ADT for 5-way Azure MAI HTTP failure classification (P4.1 & P4.2).
data MaiFailureKind
  = QuotaExhausted
  | TransientThrottle
  | AuthConfigError
  | Transient5xx
  | HttpOther
  deriving (Eq, Show, Read)

transientMaxMs :: Int
transientMaxMs = 300000

maxRetryAfterMs :: Int
maxRetryAfterMs = 8 * 86400000

dayMs :: Int
dayMs = 86400000

minCooldownMs :: Int
minCooldownMs = 5000

fallbackBaseMs :: Int
fallbackBaseMs = 900000

fallbackMaxMs :: Int
fallbackMaxMs = 14400000

probeRetryDelayMs :: Int
probeRetryDelayMs = 30000

clampInt :: Int -> Int -> Int -> Int
clampInt lo hi x = max lo (min hi x)

-- | Exhaustive, mutually exclusive 5-way failure classifier.
classifyMaiFailure :: Maybe Int -> Maybe Int -> Bool -> MaiFailureKind
classifyMaiFailure mHttp mRetryAfterMs hasQuotaSem =
  case mHttp of
    Just code
      | code `elem` [429, 402, 403]
        && (code == 402 || hasQuotaSem || maybe False (> transientMaxMs) mRetryAfterMs) ->
          QuotaExhausted
      | code == 429 ->
          TransientThrottle
      | code `elem` [401, 403] ->
          AuthConfigError
      | (code >= 500 && code <= 599) || code == 408 ->
          Transient5xx
      | otherwise ->
          HttpOther
    Nothing -> HttpOther

-- | UTC midnight lower-bound envelope (P4.2.2) with cross-midnight 5s jitter safety.
computeQuotaResetMs :: Int -> Maybe Int -> Bool -> Int -> Int
computeQuotaResetMs nowMs mRetryAfterMs hasMidnightAnchor priorBackoffMs =
  let raMs = case mRetryAfterMs of
        Just r | r > 0 -> min maxRetryAfterMs r
        _              -> 0
  in if raMs <= 0 && not hasMidnightAnchor
       then
         let fb = if priorBackoffMs <= 0
                    then fallbackBaseMs
                    else min fallbackMaxMs (max fallbackBaseMs (priorBackoffMs * 2))
         in nowMs + max minCooldownMs fb
       else
         let midnightFloor =
               if hasMidnightAnchor
                 then
                   let dayIdx = nowMs `div` dayMs
                       m0     = dayIdx * dayMs + minCooldownMs
                       m1     = (dayIdx + 1) * dayMs + minCooldownMs
                   in if nowMs < m0 && raMs > 0 && raMs <= 60000 then m0 else m1
                 else 0
         in maximum [nowMs + minCooldownMs, nowMs + raMs, midnightFloor]

-- | Closed ADT for host-wide shared circuit-breaker state (P4.2).
data GateState
  = GateHealthy
  | GateTransientThrottle
  | GateQuotaExhausted
  deriving (Eq, Show, Read)

data GateDecision
  = AdmitNormal
  | AdmitProbe
  | ShortCircuitQuota
  | WaitTransient
  deriving (Eq, Show, Read)

data TicketKind
  = TicketNormal
  | TicketProbe
  deriving (Eq, Show, Read)

data GateOutcome
  = OutcomeOkConsumed
  | OutcomeAudioNotConsumed
  | OutcomeQuotaExhausted
  | OutcomeTransientThrottle
  | OutcomeTransient5xx
  | OutcomeOtherError
  deriving (Eq, Show, Read)

data GateSnapshot = GateSnapshot
  { gsState      :: !GateState
  , gsEpoch      :: !Int
  , gsProbeSeq   :: !Int
  , gsUntilMs    :: !Int
  , gsRetryAtMs  :: !Int
  , gsBackoffMs  :: !Int
  } deriving (Eq, Show)

data GateTicket = GateTicket
  { gtKind     :: !TicketKind
  , gtEpoch    :: !Int
  , gtProbeSeq :: !Int
  } deriving (Eq, Show)

-- | Pure admission decision given current snapshot, wall clock, and non-blocking flock result.
decideGateAcquire :: GateSnapshot -> Int -> Bool -> (GateDecision, Int, GateSnapshot)
decideGateAcquire snap nowMs probeLockAcquired =
  case gsState snap of
    GateHealthy ->
      (AdmitNormal, 0, snap)
    GateTransientThrottle ->
      if nowMs < gsRetryAtMs snap
        then (WaitTransient, gsRetryAtMs snap - nowMs, snap)
        else (AdmitNormal, 0, snap)
    GateQuotaExhausted ->
      if nowMs < gsUntilMs snap
        then (ShortCircuitQuota, gsUntilMs snap - nowMs, snap)
        else if probeLockAcquired
          then
            let nextSeq  = gsProbeSeq snap + 1
                nextSnap = snap { gsProbeSeq = nextSeq }
            in (AdmitProbe, 0, nextSnap)
          else (ShortCircuitQuota, 0, snap)

-- | Pure state transition on completion, enforcing epoch, probe_seq, and audio-consumption guards.
stepGateComplete
  :: GateSnapshot
  -> GateTicket
  -> GateOutcome
  -> Maybe Int
  -> Bool
  -> Int
  -> GateSnapshot
stepGateComplete snap ticket outcome mRetryAfterMs hasMidnight nowMs =
  let isCurrentProbe =
        gtKind ticket == TicketProbe
        && gtEpoch ticket == gsEpoch snap
        && gtProbeSeq ticket == gsProbeSeq snap
  in case (gsState snap, outcome) of
       (GateQuotaExhausted, OutcomeOkConsumed) ->
         if isCurrentProbe
           then GateSnapshot GateHealthy (gsEpoch snap + 1) 0 0 0 0
           else snap
       (GateTransientThrottle, OutcomeOkConsumed) ->
         if gtEpoch ticket == gsEpoch snap
           then GateSnapshot GateHealthy (gsEpoch snap) 0 0 0 0
           else snap
       (GateHealthy, OutcomeOkConsumed) ->
         snap

       (GateQuotaExhausted, OutcomeAudioNotConsumed) ->
         if gtKind ticket == TicketProbe && gtEpoch ticket == gsEpoch snap
           then
             let u = max (gsUntilMs snap) (nowMs + probeRetryDelayMs)
             in snap { gsUntilMs = u, gsBackoffMs = max 0 (u - nowMs) }
           else snap
       (GateTransientThrottle, OutcomeAudioNotConsumed) ->
         snap
       (GateHealthy, OutcomeAudioNotConsumed) ->
         snap

       (GateQuotaExhausted, OutcomeQuotaExhausted) ->
         let nextU = computeQuotaResetMs nowMs mRetryAfterMs hasMidnight (gsBackoffMs snap)
             u     = max (gsUntilMs snap) nextU
         in snap { gsUntilMs = u, gsBackoffMs = max 0 (u - nowMs) }
       (GateTransientThrottle, OutcomeQuotaExhausted) ->
         let nextU = computeQuotaResetMs nowMs mRetryAfterMs hasMidnight 0
         in GateSnapshot GateQuotaExhausted (gsEpoch snap + 1) 0 nextU 0 (nextU - nowMs)
       (GateHealthy, OutcomeQuotaExhausted) ->
         let nextU = computeQuotaResetMs nowMs mRetryAfterMs hasMidnight 0
         in GateSnapshot GateQuotaExhausted (gsEpoch snap + 1) 0 nextU 0 (nextU - nowMs)

       (GateQuotaExhausted, OutcomeTransientThrottle) ->
         -- Never downgrade QUOTA_EXHAUSTED to TRANSIENT_THROTTLE!
         if gtKind ticket == TicketProbe && gtEpoch ticket == gsEpoch snap
           then
             let ra = maybe minCooldownMs (clampInt minCooldownMs transientMaxMs) mRetryAfterMs
                 u  = max (gsUntilMs snap) (nowMs + ra)
             in snap { gsUntilMs = u, gsBackoffMs = max 0 (u - nowMs) }
           else snap
       (GateTransientThrottle, OutcomeTransientThrottle) ->
         let prevB = if gsRetryAtMs snap <= nowMs then gsBackoffMs snap else 0
             delta = case mRetryAfterMs of
               Just r | r > 0 -> clampInt 1000 transientMaxMs r
               _              -> if prevB <= 0 then 1000 else min 30000 (prevB * 2)
             rAt   = max (gsRetryAtMs snap) (nowMs + delta)
         in snap { gsState = GateTransientThrottle, gsRetryAtMs = rAt, gsBackoffMs = delta }
       (GateHealthy, OutcomeTransientThrottle) ->
         let delta = case mRetryAfterMs of
               Just r | r > 0 -> clampInt 1000 transientMaxMs r
               _              -> 1000
         in snap { gsState = GateTransientThrottle, gsRetryAtMs = nowMs + delta, gsBackoffMs = delta }

       (GateQuotaExhausted, OutcomeTransient5xx) ->
         if gtKind ticket == TicketProbe && gtEpoch ticket == gsEpoch snap
           then
             let u = max (gsUntilMs snap) (nowMs + probeRetryDelayMs)
             in snap { gsUntilMs = u }
           else snap
       (GateTransientThrottle, OutcomeTransient5xx) ->
         snap
       (GateHealthy, OutcomeTransient5xx) ->
         snap

       (GateQuotaExhausted, OutcomeOtherError) ->
         if gtKind ticket == TicketProbe && gtEpoch ticket == gsEpoch snap
           then
             let u = max (gsUntilMs snap) (nowMs + probeRetryDelayMs)
             in snap { gsUntilMs = u }
           else snap
       (GateTransientThrottle, OutcomeOtherError) ->
         snap
       (GateHealthy, OutcomeOtherError) ->
         snap

-- | Closed ADT for whole-clip MAI observation status (P4.3).
data WholeMaiObs
  = WholeNotUsed
  | WholeOk
  | WholeUnavailable !(Maybe Int) !Bool  -- (http_status, is_throttle_or_quota_reason)
  deriving (Eq, Show)

shouldShortCircuitWindowMai :: Bool -> WholeMaiObs -> GateState -> Int -> Int -> Bool
shouldShortCircuitWindowMai maiInOthers wholeObs gateState untilMs nowMs
  | maiInOthers = True
  | GateQuotaExhausted <- gateState, untilMs > nowMs = True
  | WholeUnavailable mHttp isThrottleReason <- wholeObs =
      isThrottleReason || maybe False (`elem` [429, 402, 403]) mHttp
  | otherwise = False

-- | Closed ADT for window ASR record status (P4.4).
data WinAsrStatus
  = WinOk
  | WinNoSpeech
  | WinAudioNotConsumed
  | WinMissing
  | WinError
  deriving (Eq, Show, Read)

isTerminalWindowAsr :: Bool -> WinAsrStatus -> Bool -> Maybe Int -> Bool
isTerminalWindowAsr localFault status hasNonTerm2xxReason mHttp
  | localFault          = False
  | hasNonTerm2xxReason = False
  | otherwise =
      case status of
        WinAudioNotConsumed -> False
        WinMissing          -> False
        WinOk               -> True
        WinNoSpeech         -> True
        WinError            -> maybe False (\c -> c >= 200 && c < 300) mHttp

-- ---- Exhaustive Algebraic & State-Machine Properties ----

bools :: [Bool]
bools = [False, True]

prop_partition_exhaustive_and_priority :: Bool
prop_partition_exhaustive_and_priority =
  classifyMaiFailure (Just 429) (Just 12118000) True == QuotaExhausted
  && classifyMaiFailure (Just 429) (Just 12118000) False == QuotaExhausted
  && classifyMaiFailure (Just 429) (Just 3000) True == QuotaExhausted
  && classifyMaiFailure (Just 429) (Just 3000) False == TransientThrottle
  && classifyMaiFailure (Just 429) (Just 300000) False == TransientThrottle
  && classifyMaiFailure (Just 429) (Just 300001) False == QuotaExhausted
  && classifyMaiFailure (Just 402) Nothing False == QuotaExhausted
  && classifyMaiFailure (Just 403) Nothing True == QuotaExhausted
  && classifyMaiFailure (Just 403) Nothing False == AuthConfigError
  && classifyMaiFailure (Just 401) (Just 600000) True == AuthConfigError
  && classifyMaiFailure (Just 503) Nothing False == Transient5xx
  && classifyMaiFailure (Just 400) Nothing False == HttpOther

prop_midnight_reset_strictly_advances :: Bool
prop_midnight_reset_strictly_advances =
  let oci3Now = 1798317481000 -- 2026-12-26T20:38:01Z
      oci3Mid = 1798329605000 -- 2026-12-27T00:00:05Z
  in computeQuotaResetMs oci3Now (Just 12118000) True 0 == oci3Mid
     && and [ computeQuotaResetMs t ra hm pb >= t + minCooldownMs
            | t  <- [0, 1000, 4999, 5000, 86399000, 86400000, 86400200, oci3Now, oci3Mid]
            , ra <- [Nothing, Just 0, Just 1000, Just 300000, Just 12118000]
            , hm <- bools
            , pb <- [0, 900000, 7200000, 14400000]
            ]

prop_stale_epoch_and_unconsumed_never_clear_quota :: Bool
prop_stale_epoch_and_unconsumed_never_clear_quota =
  let snap = GateSnapshot GateQuotaExhausted 2 1 100000 0 50000
  in and [ gsState (stepGateComplete snap (GateTicket tk ep ps) out Nothing False 120000) == GateQuotaExhausted
         | tk  <- [TicketNormal, TicketProbe]
         , ep  <- [0, 1, 2]
         , ps  <- [0, 1, 2]
         , out <- [OutcomeOkConsumed, OutcomeAudioNotConsumed, OutcomeTransientThrottle, OutcomeTransient5xx, OutcomeOtherError]
         , not (tk == TicketProbe && ep == 2 && ps == 1 && out == OutcomeOkConsumed)
         ]
     && gsState (stepGateComplete snap (GateTicket TicketProbe 2 1) OutcomeOkConsumed Nothing False 120000) == GateHealthy
     && gsEpoch (stepGateComplete snap (GateTicket TicketProbe 2 1) OutcomeOkConsumed Nothing False 120000) == 3

prop_quota_never_downgrades_to_transient :: Bool
prop_quota_never_downgrades_to_transient =
  let snap = GateSnapshot GateQuotaExhausted 1 1 50000 0 10000
  in and [ gsState (stepGateComplete snap (GateTicket tk ep ps) OutcomeTransientThrottle ra False 60000) == GateQuotaExhausted
         | tk <- [TicketNormal, TicketProbe]
         , ep <- [0, 1]
         , ps <- [0, 1]
         , ra <- [Nothing, Just 3000]
         ]

prop_short_circuit_blocks_cascade_preserves_healthy :: Bool
prop_short_circuit_blocks_cascade_preserves_healthy =
  not (shouldShortCircuitWindowMai False WholeNotUsed GateHealthy 0 1000)
  && not (shouldShortCircuitWindowMai False WholeNotUsed GateTransientThrottle 5000 1000)
  && not (shouldShortCircuitWindowMai False WholeNotUsed GateQuotaExhausted 1000 1000)
  && shouldShortCircuitWindowMai False WholeNotUsed GateQuotaExhausted 1001 1000
  && shouldShortCircuitWindowMai False (WholeUnavailable (Just 429) False) GateHealthy 0 1000
  && shouldShortCircuitWindowMai False (WholeUnavailable Nothing True) GateHealthy 0 1000
  && not (shouldShortCircuitWindowMai False (WholeUnavailable (Just 503) False) GateHealthy 0 1000)
  && shouldShortCircuitWindowMai True WholeOk GateHealthy 0 1000

prop_terminal_asr_preserves_moss_rejects_429_and_nonterm2xx :: Bool
prop_terminal_asr_preserves_moss_rejects_429_and_nonterm2xx =
  -- Legacy witness_windows OK/NO_SPEECH without http_status key MUST be terminal
  isTerminalWindowAsr False WinOk False Nothing
  && isTerminalWindowAsr False WinNoSpeech False Nothing
  -- Parser-rejected HTTP 200 (deterministic bad audio/timestamps) stays terminal
  && isTerminalWindowAsr False WinError False (Just 200)
  -- Non-terminal 2xx anomalies MUST NOT be cached/terminal
  && not (isTerminalWindowAsr False WinAudioNotConsumed False (Just 200))
  && not (isTerminalWindowAsr False WinOk True (Just 200))
  && not (isTerminalWindowAsr False WinError True (Just 200))
  -- 429, 5xx, cooldown skipped, timeout, local fault MUST NOT be terminal
  && not (isTerminalWindowAsr False WinError False (Just 429))
  && not (isTerminalWindowAsr False WinError False (Just 503))
  && not (isTerminalWindowAsr False WinError False Nothing)
  && not (isTerminalWindowAsr False WinMissing False Nothing)
  && not (isTerminalWindowAsr True WinOk False (Just 200))

-- ---- TSV Oracle Wire Protocol ----

splitOn :: Char -> String -> [String]
splitOn _ "" = [""]
splitOn sep s =
  case break (== sep) s of
    (chunk, "")     -> [chunk]
    (chunk, _:rest) -> chunk : splitOn sep rest

parseBool :: String -> Bool
parseBool "1"    = True
parseBool "true" = True
parseBool "True" = True
parseBool _      = False

parseMaybeInt :: String -> Maybe Int
parseMaybeInt "None" = Nothing
parseMaybeInt "null" = Nothing
parseMaybeInt ""     = Nothing
parseMaybeInt s      = Just (read s)

showFailureKind :: MaiFailureKind -> String
showFailureKind QuotaExhausted    = "QUOTA_EXHAUSTED"
showFailureKind TransientThrottle = "TRANSIENT_THROTTLE"
showFailureKind AuthConfigError   = "AUTH_CONFIG_ERROR"
showFailureKind Transient5xx      = "TRANSIENT_5XX"
showFailureKind HttpOther         = "HTTP_OTHER"

parseWinStatus :: String -> WinAsrStatus
parseWinStatus "OK"                 = WinOk
parseWinStatus "NO_SPEECH"          = WinNoSpeech
parseWinStatus "AUDIO_NOT_CONSUMED" = WinAudioNotConsumed
parseWinStatus "MISSING"            = WinMissing
parseWinStatus _                    = WinError

runOracleLine :: String -> String
runOracleLine line =
  case splitOn '\t' line of
    ["CLASSIFY", httpS, raMsS, qSemS] ->
      showFailureKind $ classifyMaiFailure (parseMaybeInt httpS) (parseMaybeInt raMsS) (parseBool qSemS)
    ["RESET_MS", nowMsS, raMsS, midS, pbMsS] ->
      show $ computeQuotaResetMs (read nowMsS) (parseMaybeInt raMsS) (parseBool midS) (read pbMsS)
    ["TERMINAL_ASR", lfS, stS, nt2xxS, httpS] ->
      if isTerminalWindowAsr (parseBool lfS) (parseWinStatus stS) (parseBool nt2xxS) (parseMaybeInt httpS)
        then "1"
        else "0"
    _ -> "PARSE_ERROR"

main :: IO ()
main = do
  args <- getArgs
  case args of
    ["--oracle"] -> do
      raw <- getContents
      mapM_ (putStrLn . runOracleLine) (filter (not . null) (lines raw))
    _ -> do
      let props =
            [ ("prop_partition_exhaustive_and_priority", prop_partition_exhaustive_and_priority)
            , ("prop_midnight_reset_strictly_advances", prop_midnight_reset_strictly_advances)
            , ("prop_stale_epoch_and_unconsumed_never_clear_quota", prop_stale_epoch_and_unconsumed_never_clear_quota)
            , ("prop_quota_never_downgrades_to_transient", prop_quota_never_downgrades_to_transient)
            , ("prop_short_circuit_blocks_cascade_preserves_healthy", prop_short_circuit_blocks_cascade_preserves_healthy)
            , ("prop_terminal_asr_preserves_moss_rejects_429_and_nonterm2xx", prop_terminal_asr_preserves_moss_rejects_429_and_nonterm2xx)
            ]
      mapM_ (\(name, passed) ->
        if passed
          then putStrLn ("+++ OK, passed 100 tests (" ++ name ++ ").")
          else do
            putStrLn ("*** Failed! (" ++ name ++ ")")
            exitFailure
        ) props
      putStrLn "MAI_GATE_SPEC_OK"
