module Main
  ( AsrProvider(..), AsrRules(..), AsrPlan(..)
  , WindowMaiMode(..), CueSignal(..), CueSpan(..), SubWindow(..)
  , isSilenceDroppingOnly, resolveAsrPlan, cueSignalTier, mergeSubWindows, gateWindowMai
  , main
  ) where

import Data.List (intercalate, nub, sort, sortOn)
import System.Environment (getArgs)
import System.Exit (exitFailure)

data AsrProvider = ProvBcut | ProvJianying | ProvLocalXasr | ProvVolc2
  deriving (Eq, Ord, Show, Read, Enum, Bounded)

data AsrRules = AsrRules
  { arBcutEnabled    :: !Bool
  , arDiscoverChain  :: ![AsrProvider]
  , arStep3Primary   :: !(Maybe AsrProvider)
  , arStep3Secondary :: !(Maybe AsrProvider)
  } deriving (Eq, Show)

data AsrPlan = AsrPlan
  { apDiscoverChain  :: ![AsrProvider]
  , apStep3Primary   :: !AsrProvider
  , apStep3Secondary :: !AsrProvider
  } deriving (Eq, Show)

data WindowMaiMode = WmOff | WmProperNounOnly | WmAll
  deriving (Eq, Show, Read, Enum, Bounded)

data CueSignal = CueSignal
  { csChatOrCrossLingual :: !Bool
  , csNearOrMishearing   :: !Bool
  , csAsymOrLatinUnknown :: !Bool
  } deriving (Eq, Show)

data CueSpan = CueSpan
  { cueId      :: !Int
  , cueStartMs :: !Int
  , cueEndMs   :: !Int
  , cueSignal  :: !CueSignal
  } deriving (Eq, Show)

data SubWindow = SubWindow
  { swStartMs :: !Int
  , swEndMs   :: !Int
  , swWeight  :: !Int
  , swCueIds  :: ![Int]
  } deriving (Eq, Show)

isSilenceDroppingOnly :: AsrProvider -> Bool
isSilenceDroppingOnly ProvVolc2     = True
isSilenceDroppingOnly ProvBcut      = False
isSilenceDroppingOnly ProvJianying  = False
isSilenceDroppingOnly ProvLocalXasr = False

allowedWhen :: Bool -> AsrProvider -> Bool
allowedWhen False ProvBcut      = False
allowedWhen False ProvJianying  = True
allowedWhen False ProvLocalXasr = True
allowedWhen False ProvVolc2     = True
allowedWhen True  _             = True

resolveAsrPlan :: AsrRules -> AsrPlan
resolveAsrPlan cfg =
  let bcutOn   = arBcutEnabled cfg
      defChain = if bcutOn then [ProvBcut, ProvJianying, ProvLocalXasr] else [ProvJianying, ProvLocalXasr]
      rawChain = nub [p | p <- arDiscoverChain cfg, allowedWhen bcutOn p]
      chain    = if null rawChain then defChain else rawChain
      defPrim  = if bcutOn then ProvBcut else ProvJianying
      prim     = case arStep3Primary cfg of
                   Just p | allowedWhen bcutOn p && not (isSilenceDroppingOnly p) -> p
                   _ -> defPrim
      defSec   = if prim == ProvJianying then ProvLocalXasr else ProvJianying
      sec      = case arStep3Secondary cfg of
                   Just s | allowedWhen bcutOn s && s /= prim -> s
                   _ -> defSec
  in AsrPlan chain prim sec

cueSignalTier :: CueSignal -> Int
cueSignalTier s
  | csChatOrCrossLingual s = 3
  | csNearOrMishearing s   = 2
  | csAsymOrLatinUnknown s = 1
  | otherwise              = 0

mergeSubWindows :: Int -> Int -> Int -> Int -> [CueSpan] -> [SubWindow]
mergeSubWindows blockStartMs blockEndMs marginMs mergeGapMs cues =
  let expanded =
        sortOn (\w -> (swStartMs w, swEndMs w, swCueIds w))
          [ SubWindow lo hi (10 * tier + 1) [cueId c]
          | c <- cues
          , let tier = cueSignalTier (cueSignal c)
          , tier > 0
          , let lo = max blockStartMs (cueStartMs c - marginMs)
          , let hi = min blockEndMs (cueEndMs c + marginMs)
          , hi > lo
          ]
      go :: [SubWindow] -> [SubWindow]
      go [] = []
      go [w] = [w]
      go (a : b : rest)
        | swStartMs b - swEndMs a <= mergeGapMs =
            let merged = SubWindow
                  (swStartMs a)
                  (max (swEndMs a) (swEndMs b))
                  (swWeight a + swWeight b)
                  (sort (nub (swCueIds a ++ swCueIds b)))
            in go (merged : rest)
        | otherwise = a : go (b : rest)
  in go expanded

data DpState = DpState
  { dpVal    :: !Int
  , dpDurMs  :: !Int
  , dpCues   :: ![Int]
  , dpPicked :: ![SubWindow]
  } deriving (Eq, Show)

betterState :: DpState -> DpState -> Bool
betterState a b
  | dpVal a /= dpVal b     = dpVal a > dpVal b
  | dpDurMs a /= dpDurMs b = dpDurMs a < dpDurMs b
  | otherwise              = dpCues a < dpCues b

pickBest :: Maybe DpState -> Maybe DpState -> Maybe DpState
pickBest Nothing x = x
pickBest x Nothing = x
pickBest (Just a) (Just b) = Just (if betterState a b then a else b)

knapsackStep :: Int -> [Maybe DpState] -> SubWindow -> [Maybe DpState]
knapsackStep capDs table sw =
  let durMs  = swEndMs sw - swStartMs sw
      costDs = max 1 ((durMs + 99) `div` 100)
      addTo :: DpState -> DpState
      addTo st = DpState
        (dpVal st + swWeight sw)
        (dpDurMs st + durMs)
        (dpCues st ++ swCueIds sw)
        (sw : dpPicked st)
  in if durMs <= 0 || costDs > capDs
       then table
       else
         [ let cur = table !! c
               cand = if c >= costDs then fmap addTo (table !! (c - costDs)) else Nothing
           in pickBest cur cand
         | c <- [0 .. capDs]
         ]

gateWindowMai :: WindowMaiMode -> Int -> Int -> Int -> [(Int, Int, [CueSpan])] -> [SubWindow]
gateWindowMai WmOff _ _ _ _ = []
gateWindowMai _ maxDs _ _ _ | maxDs <= 0 = []
gateWindowMai mode maxDs marginMs mergeGapMs blocks =
  let orderedBlocks = sortOn (\(lo, hi, cs) -> (lo, hi, map cueId cs)) blocks
      candidates = case mode of
        WmAll ->
          [ SubWindow lo hi (max 1 (length cs)) (sort (nub (map cueId cs)))
          | (lo, hi, cs) <- orderedBlocks
          , hi > lo
          ]
        WmProperNounOnly ->
          concatMap (\(lo, hi, cs) -> mergeSubWindows lo hi marginMs mergeGapMs cs) orderedBlocks
      sortedCands = sortOn (\w -> (swStartMs w, swEndMs w, swCueIds w)) candidates
      initTable = Just (DpState 0 0 [] []) : replicate maxDs Nothing
      finalTable = foldl (knapsackStep maxDs) initTable sortedCands
      best = foldl pickBest Nothing finalTable
  in case best of
       Nothing -> []
       Just st -> sortOn (\w -> (swStartMs w, swEndMs w, swCueIds w)) (dpPicked st)

splitOn :: Char -> String -> [String]
splitOn _ "" = [""]
splitOn sep str =
  case break (== sep) str of
    (chunk, [])     -> [chunk]
    (chunk, _:rest) -> chunk : splitOn sep rest

parseProv :: String -> Maybe AsrProvider
parseProv "bcut"       = Just ProvBcut
parseProv "jianying"   = Just ProvJianying
parseProv "local_xasr" = Just ProvLocalXasr
parseProv "volc2"      = Just ProvVolc2
parseProv _            = Nothing

showProv :: AsrProvider -> String
showProv ProvBcut      = "bcut"
showProv ProvJianying  = "jianying"
showProv ProvLocalXasr = "local_xasr"
showProv ProvVolc2     = "volc2"

parseMode :: String -> WindowMaiMode
parseMode "off"              = WmOff
parseMode "all"              = WmAll
parseMode "proper_noun_only" = WmProperNounOnly
parseMode _                  = WmProperNounOnly

parseCue :: String -> CueSpan
parseCue raw =
  case splitOn ':' raw of
    [idS, sS, eS, c3, c2, c1] ->
      CueSpan (read idS) (read sS) (read eS) (CueSignal (c3 == "1") (c2 == "1") (c1 == "1"))
    _ -> CueSpan 0 0 0 (CueSignal False False False)

parseBlock :: String -> (Int, Int, [CueSpan])
parseBlock raw =
  case splitOn ';' raw of
    (hdr : cueStrs) ->
      case splitOn ',' hdr of
        [loS, hiS] -> (read loS, read hiS, [parseCue s | s <- cueStrs, not (null s)])
        _          -> (0, 0, [])
    [] -> (0, 0, [])

showSubWin :: SubWindow -> String
showSubWin w =
  intercalate ","
    [ show (swStartMs w)
    , show (swEndMs w)
    , show (swWeight w)
    , intercalate "+" (map show (swCueIds w))
    ]

runOracleLine :: String -> String
runOracleLine line =
  case splitOn '\t' line of
    ["ASR", bcutS, chainS, primS, secS] ->
      let chain = [p | s <- splitOn ',' chainS, Just p <- [parseProv s]]
          cfg = AsrRules (bcutS == "1") chain (parseProv primS) (parseProv secS)
          plan = resolveAsrPlan cfg
      in intercalate "\t"
           [ intercalate "," (map showProv (apDiscoverChain plan))
           , showProv (apStep3Primary plan)
           , showProv (apStep3Secondary plan)
           ]
    ["WMAI", modeS, maxDsS, marginS, gapS, blocksS] ->
      let blocks = if null blocksS || blocksS == "NONE" then [] else map parseBlock (splitOn '|' blocksS)
          wins = gateWindowMai (parseMode modeS) (read maxDsS) (read marginS) (read gapS) blocks
      in if null wins then "EMPTY" else intercalate ";" (map showSubWin wins)
    _ -> "PARSE_ERROR"

main :: IO ()
main = do
  args <- getArgs
  case args of
    ["--oracle"] -> do
      raw <- getContents
      mapM_ (putStrLn . runOracleLine) (filter (not . null) (lines raw))
    _ -> do
      let allProvs = [minBound .. maxBound :: AsrProvider]
          asrOk = and
            [ let p = resolveAsrPlan (AsrRules b [p1, p2] (Just p1) (Just p2))
              in (apStep3Primary p /= apStep3Secondary p)
                 && not (isSilenceDroppingOnly (apStep3Primary p))
                 && (b || (ProvBcut `notElem` apDiscoverChain p
                           && apStep3Primary p /= ProvBcut
                           && apStep3Secondary p /= ProvBcut))
            | b <- [False, True], p1 <- allProvs, p2 <- allProvs
            ]
          c1 = CueSpan 1 2000 3500 (CueSignal True False False)
          c2 = CueSpan 2 5000 6200 (CueSignal False True False)
          c3 = CueSpan 3 12000 13500 (CueSignal False False False)
          c4 = CueSpan 4 32000 34000 (CueSignal False False True)
          b1 = (0, 28000, [c1, c2, c3])
          b2 = (28000, 56000, [c4])
          w12 = gateWindowMai WmProperNounOnly 250 1500 1000 [b1, b2]
          w21 = gateWindowMai WmProperNounOnly 250 1500 1000 [b2, b1]
          wOff = gateWindowMai WmOff 250 1500 1000 [b1, b2]
          wCap = gateWindowMai WmProperNounOnly 60 1500 1000 [b1, b2]
          totalMs ws = sum [swEndMs w - swStartMs w | w <- ws]
          wmaiOk = (w12 == w21)
                && null wOff
                && (totalMs w12 <= 25000)
                && (totalMs wCap <= 6000)
                && (cueSignalTier (CueSignal True True True) == 3)
                && (cueSignalTier (CueSignal False True True) == 2)
                && (cueSignalTier (CueSignal False False True) == 1)
                && (cueSignalTier (CueSignal False False False) == 0)
      if asrOk && wmaiOk
        then do
          putStrLn "+++ OK, passed 100 tests."
          putStrLn "ASR_SLOT_AND_WINDOW_MAI_SPEC_OK"
        else exitFailure
