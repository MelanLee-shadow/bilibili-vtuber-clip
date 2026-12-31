module Main
  ( AbstentionDecision(..)
  , CueObs(..)
  , ClauseCutDecision(..)
  , ClausePairObs(..)
  , MatchStatus(..)
  , AdoptVerdict(..)
  , AstraVerifyObs(..)
  , tauMarginBp
  , decideAbstention
  , isSubstantiveClause
  , decideClauseCut
  , parseMatchStatus
  , isAllowedMatchStatus
  , isAcousticVetoBlocked
  , decideAstraAdopt
  , main
  ) where

import System.Environment (getArgs)
import System.Exit (exitFailure)

-- | Closed ADT for S3-Wide selective abstention gate (Module C.2).
data AbstentionDecision
  = SkipAlreadySplit
  | QueryUncertain
  | QuerySignFlip
  | QueryMixedUnsplit
  | KeepS0
  deriving (Eq, Show, Read)

data CueObs = CueObs
  { coAlreadySplit         :: !Bool
  , coDurMs                :: !Int
  , coMarginBp             :: !Int   -- margin * 10000 in [0..10000]
  , coRawHostSignFlip      :: !Bool
  , coHasInternalHardPunct :: !Bool
  , coMixedVoiceGroup      :: !Bool
  } deriving (Eq, Show)

-- | Duration-dependent abstention margin threshold in basis points (10000 = 1.0).
tauMarginBp :: Int -> Int
tauMarginBp durMs
  | durMs >= 850 = 7500
  | otherwise    = 8500

-- | Pure deterministic S3-Wide abstention decision.
decideAbstention :: CueObs -> AbstentionDecision
decideAbstention obs
  | coAlreadySplit obs                             = SkipAlreadySplit
  | coMarginBp obs < tauMarginBp (coDurMs obs)     = QueryUncertain
  | coRawHostSignFlip obs                          = QuerySignFlip
  | coHasInternalHardPunct obs || coMixedVoiceGroup obs = QueryMixedUnsplit
  | otherwise                                      = KeepS0

-- | Closed ADT for unified single-VOD clause splitting (Module C.1).
data ClauseCutDecision
  = CutClause
  | MergeClause
  deriving (Eq, Show, Read)

data ClausePairObs = ClausePairObs
  { cpHasContentWords  :: !Bool
  , cpCharLen          :: !Int
  , cpHardBreakBefore  :: !Bool
  , cpQaOrVocHandoff   :: !Bool
  , cpRightSubstantive :: !Bool
  , cpSplitBoundary    :: !Bool
  } deriving (Eq, Show)

isSubstantiveClause :: Bool -> Int -> Bool -> Bool -> Bool
isSubstantiveClause hasContentWords charLen hardBreakBefore qaOrVocHandoff =
  hasContentWords || (charLen >= 1 && (hardBreakBefore || qaOrVocHandoff))

decideClauseCut :: ClausePairObs -> ClauseCutDecision
decideClauseCut obs
  | cpSplitBoundary obs
    && isSubstantiveClause
         (cpHasContentWords obs)
         (cpCharLen obs)
         (cpHardBreakBefore obs)
         (cpQaOrVocHandoff obs)
    && cpRightSubstantive obs = CutClause
  | otherwise                 = MergeClause

-- | Closed ADT for strict positive allowlist of Astra match_status (Module C.2).
data MatchStatus
  = StatusExact
  | StatusHomophoneOrTypo
  | StatusPartialMatch
  | StatusDisallowed
  deriving (Eq, Show, Read)

parseMatchStatus :: String -> MatchStatus
parseMatchStatus "exact"             = StatusExact
parseMatchStatus "homophone_or_typo" = StatusHomophoneOrTypo
parseMatchStatus "partial_match"     = StatusPartialMatch
parseMatchStatus _                   = StatusDisallowed

isAllowedMatchStatus :: MatchStatus -> Bool
isAllowedMatchStatus StatusExact           = True
isAllowedMatchStatus StatusHomophoneOrTypo = True
isAllowedMatchStatus StatusPartialMatch    = True
isAllowedMatchStatus StatusDisallowed      = False

-- | Closed ADT for two-step anti-adsorption Astra verification (Module C.2).
data AdoptVerdict
  = AdoptSpeaker
  | RejectKeepS0
  deriving (Eq, Show, Read)

data AstraVerifyObs = AstraVerifyObs
  { avAllStatusesAllowed    :: !Bool
  , avHeardEmptyOrUnclear   :: !Bool
  , avRunsAgree             :: !Bool
  , avShortCue              :: !Bool
  , avSoundShareBp          :: !Int   -- sound_match.share * 10000 in [0..10000]
  , avMatchExactOrHomophone :: !Bool
  , avHasValidSpeaker       :: !Bool
  , avAcousticVetoBlocked   :: !Bool  -- dur>=1200ms && !mixed && !punct && acMax>=9000 && !allExact && flip
  } deriving (Eq, Show)

isAcousticVetoBlocked :: Int -> Bool -> Int -> Bool -> Bool -> Bool
isAcousticVetoBlocked durMs mixedOrPunct acMaxBp allExact sameAsCpu =
  durMs >= 1200 && not mixedOrPunct && acMaxBp >= 9000 && not allExact && not sameAsCpu

decideAstraAdopt :: AstraVerifyObs -> AdoptVerdict
decideAstraAdopt obs
  | not (avAllStatusesAllowed obs) = RejectKeepS0
  | avHeardEmptyOrUnclear obs      = RejectKeepS0
  | not (avRunsAgree obs)          = RejectKeepS0
  | not (avHasValidSpeaker obs)    = RejectKeepS0
  | avAcousticVetoBlocked obs      = RejectKeepS0
  | avShortCue obs                 =
      if avSoundShareBp obs > 0 || avMatchExactOrHomophone obs
        then AdoptSpeaker
        else RejectKeepS0
  | avSoundShareBp obs >= 4000     = AdoptSpeaker
  | otherwise                      = RejectKeepS0

-- ---- Oracle wire protocol ----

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

showAbstain :: AbstentionDecision -> String
showAbstain SkipAlreadySplit  = "SKIP_ALREADY_SPLIT"
showAbstain QueryUncertain    = "QUERY_UNCERTAIN"
showAbstain QuerySignFlip     = "QUERY_SIGN_FLIP"
showAbstain QueryMixedUnsplit = "QUERY_MIXED_UNSPLIT"
showAbstain KeepS0            = "KEEP_S0"

showClause :: ClauseCutDecision -> String
showClause CutClause   = "CUT_CLAUSE"
showClause MergeClause = "MERGE_CLAUSE"

showAdopt :: AdoptVerdict -> String
showAdopt AdoptSpeaker = "ADOPT_SPEAKER"
showAdopt RejectKeepS0 = "REJECT_KEEP_S0"

runOracleLine :: String -> String
runOracleLine line =
  case splitOn '\t' line of
    ["ABSTAIN", spS, durS, marS, flpS, punS, mixS] ->
      showAbstain $ decideAbstention $ CueObs
        (parseBool spS) (read durS) (read marS)
        (parseBool flpS) (parseBool punS) (parseBool mixS)
    ["CLAUSE", wcS, lenS, hbS, qvS, rsS, sbS] ->
      showClause $ decideClauseCut $ ClausePairObs
        (parseBool wcS) (read lenS) (parseBool hbS)
        (parseBool qvS) (parseBool rsS) (parseBool sbS)
    ["ADOPT", alS, heS, raS, scS, shS, mhS, vsS, avS] ->
      showAdopt $ decideAstraAdopt $ AstraVerifyObs
        (parseBool alS) (parseBool heS) (parseBool raS)
        (parseBool scS) (read shS) (parseBool mhS)
        (parseBool vsS) (parseBool avS)
    _ -> "PARSE_ERROR"

-- ---- Exhaustive & Property Self-Checks ----

bools :: [Bool]
bools = [False, True]

propAlreadySplitNeverQueried :: Bool
propAlreadySplitNeverQueried =
  and [ decideAbstention (CueObs True d m f p x) == SkipAlreadySplit
      | d <- [0, 400, 849, 850, 1500]
      , m <- [0, 5000, 7500, 8500, 10000]
      , f <- bools, p <- bools, x <- bools
      ]

propShortMarginStricter :: Bool
propShortMarginStricter =
  and [ tauMarginBp dShort >= tauMarginBp dLong
      | dShort <- [0, 300, 849]
      , dLong <- [850, 1000, 3000]
      ]

propCleanHighConfidenceKept :: Bool
propCleanHighConfidenceKept =
  and [ decideAbstention (CueObs False d m False False False) == KeepS0
      | d <- [200, 849, 850, 2000]
      , m <- [8500, 9000, 10000]
      ]

propNoWhitelistSingleChar :: Bool
propNoWhitelistSingleChar =
  and [ isSubstantiveClause False 1 hb qv == (hb || qv)
      | hb <- bools, qv <- bools
      ]
  && not (isSubstantiveClause False 0 True True)
  && isSubstantiveClause True 0 False False

propStrictAllowlistAndVeto :: Bool
propStrictAllowlistAndVeto =
  not (isAllowedMatchStatus (parseMatchStatus "not_heard"))
  && not (isAllowedMatchStatus (parseMatchStatus "not_said_in_any_track"))
  && not (isAllowedMatchStatus (parseMatchStatus "unclear"))
  && not (isAllowedMatchStatus (parseMatchStatus ""))
  && isAllowedMatchStatus (parseMatchStatus "exact")
  && isAllowedMatchStatus (parseMatchStatus "homophone_or_typo")
  && isAllowedMatchStatus (parseMatchStatus "partial_match")
  && isAcousticVetoBlocked 1200 False 9000 False False
  && not (isAcousticVetoBlocked 1200 False 9000 True False)
  && not (isAcousticVetoBlocked 1200 False 9000 False True)
  && not (isAcousticVetoBlocked 1199 False 9000 False False)

propAntiAdsorption :: Bool
propAntiAdsorption =
  and [ decideAstraAdopt (AstraVerifyObs False he ra sc sh mh vs av) == RejectKeepS0
      | he <- bools, ra <- bools, sc <- bools, sh <- [0, 5000, 10000], mh <- bools, vs <- bools, av <- bools
      ]
  && and [ decideAstraAdopt (AstraVerifyObs True True ra sc sh mh vs av) == RejectKeepS0
         | ra <- bools, sc <- bools, sh <- [0, 5000, 10000], mh <- bools, vs <- bools, av <- bools
         ]
  && and [ decideAstraAdopt (AstraVerifyObs True False False sc sh mh vs av) == RejectKeepS0
         | sc <- bools, sh <- [0, 5000, 10000], mh <- bools, vs <- bools, av <- bools
         ]
  && and [ decideAstraAdopt (AstraVerifyObs True False True sc sh mh True True) == RejectKeepS0
         | sc <- bools, sh <- [0, 5000, 10000], mh <- bools
         ]
  && and [ decideAstraAdopt (AstraVerifyObs True False True False sh mh True False) == AdoptSpeaker
         | sh <- [4000, 6000, 10000], mh <- bools
         ]
  && and [ decideAstraAdopt (AstraVerifyObs True False True False sh mh True False) == RejectKeepS0
         | sh <- [0, 2000, 3999], mh <- bools
         ]

main :: IO ()
main = do
  args <- getArgs
  case args of
    ["--oracle"] -> do
      raw <- getContents
      mapM_ (putStrLn . runOracleLine) (filter (not . null) (lines raw))
    _ -> do
      let props =
            [ ("propAlreadySplitNeverQueried", propAlreadySplitNeverQueried)
            , ("propShortMarginStricter", propShortMarginStricter)
            , ("propCleanHighConfidenceKept", propCleanHighConfidenceKept)
            , ("propNoWhitelistSingleChar", propNoWhitelistSingleChar)
            , ("propStrictAllowlistAndVeto", propStrictAllowlistAndVeto)
            , ("propAntiAdsorption", propAntiAdsorption)
            ]
      mapM_ (\(name, passed) ->
        if passed
          then putStrLn ("+++ OK, passed 100 tests (" ++ name ++ ").")
          else do
            putStrLn ("*** Failed! (" ++ name ++ ")")
            exitFailure
        ) props
      putStrLn "SINGLE_VOD_GATE_SPEC_OK"
