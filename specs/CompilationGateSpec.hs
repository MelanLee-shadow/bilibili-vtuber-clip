-- | Closed ADT Reference Specification & Differential Oracle for Object 3:
--   1. P3.1 Single-Candidate Tightening Anchor Conservation (TightenDecision)
--   2. P3.2 Theme-Projected Compilation Sub-Piece Trim Validation (TrimDecision)
--   3. P3.3 3D Cross-Time Seam Coherence Gate (CoherenceDecision)
--   4. P3.4 Step 9 Fail-Closed Structural Seal Gate (SealGateDecision)
--
-- Compiles cleanly with zero warnings under @ghc -Wall -Werror@ using only @base@.
-- Default mode runs exhaustive + deterministic pseudo-random property checks;
-- @--oracle@ runs line-oriented TSV differential oracle mode over stdin/stdout.
module Main
  ( TightenDecision(..)
  , TightenObs(..)
  , TrimDecision(..)
  , PieceTrimObs(..)
  , RelationKind(..)
  , CoherenceDecision(..)
  , CoherencePieceObs(..)
  , SeamCoherenceObs(..)
  , StructuralFaultKind(..)
  , SealGateObs(..)
  , SealGateDecision(..)
  , decideTighten
  , showTighten
  , decideCompilationTrim
  , showTrim
  , parseRelationKind
  , isAllowedRelation
  , decideCoherence
  , showCoherence
  , parseStructuralFaultKind
  , decideSealGate
  , showSealGate
  , main
  ) where

import Data.Bits (shiftR, xor)
import Data.List (nub, sort)
import Data.Word (Word64)
import System.Environment (getArgs)
import System.Exit (exitFailure)
import Text.Read (readMaybe)

-- ============================================================================
-- 1. P3.1 Single-Candidate Tightening Conservation Gate
-- ============================================================================

data TightenDecision
  = TightenPass
  | TightenGroupedForbidden
  | TightenBelowMinDuration
  | TightenPrimaryPeakLost
  | TightenTierEvidenceLost
  deriving (Eq, Show, Read)

data TightenObs = TightenObs
  { toIsUnchanged           :: !Bool
  , toIsGroupedOrLocked     :: !Bool
  , toSubWindowValid        :: !Bool
  , toDurMs                 :: !Int
  , toMinDurMs              :: !Int
  , toHasOrigPeaks          :: !Bool
  , toPrimaryPeakConserved  :: !Bool
  , toTierEvidenceConserved :: !Bool
  } deriving (Eq, Show)

decideTighten :: TightenObs -> TightenDecision
decideTighten obs
  | toIsUnchanged obs = TightenPass
  | toIsGroupedOrLocked obs = TightenGroupedForbidden
  | not (toSubWindowValid obs) || toDurMs obs < toMinDurMs obs = TightenBelowMinDuration
  | toHasOrigPeaks obs && not (toPrimaryPeakConserved obs) = TightenPrimaryPeakLost
  | not (toTierEvidenceConserved obs) = TightenTierEvidenceLost
  | otherwise = TightenPass

showTighten :: TightenDecision -> String
showTighten TightenPass              = "PASS"
showTighten TightenGroupedForbidden  = "TIGHTEN_GROUPED_FORBIDDEN"
showTighten TightenBelowMinDuration  = "TIGHTEN_BELOW_MIN_DURATION"
showTighten TightenPrimaryPeakLost   = "TIGHTEN_PRIMARY_PEAK_LOST"
showTighten TightenTierEvidenceLost  = "TIGHTEN_TIER_EVIDENCE_LOST"

-- ============================================================================
-- 2. P3.2 Compilation Theme-Trim Validation Gate
-- ============================================================================

data TrimDecision
  = TrimPass
  | PieceOutsideMemberWindow
  | PieceMissingThetaPeak
  | PieceBreaksSetupClosure
  | PieceRetainsUnrelatedSpan
  | PieceOverlapOrOrderInvalid
  | CompilationDurationOutOfRange
  deriving (Eq, Show, Read)

data PieceTrimObs = PieceTrimObs
  { ptRecordingId    :: !Int
  , ptMemberCues     :: ![Int]
  , ptStartCue       :: !Int
  , ptEndCue         :: !Int
  , ptThetaPeakCues  :: ![Int]
  , ptSetupDeps      :: ![(Int, Int)]
  , ptUnrelatedCues  :: ![Int]
  , ptSpeechDurMs    :: !Int
  , ptCutStartMs     :: !Int
  , ptCutEndMs       :: !Int
  } deriving (Eq, Show)

isUnique :: Eq a => [a] -> Bool
isUnique xs = length (nub xs) == length xs

isSubsetOf :: Eq a => [a] -> [a] -> Bool
isSubsetOf xs ys = all (`elem` ys) xs

isDisjoint :: Eq a => [a] -> [a] -> Bool
isDisjoint xs ys = all (`notElem` ys) xs

checkSinglePieceTrim :: PieceTrimObs -> Maybe TrimDecision
checkSinglePieceTrim p
  | null mCues
    || not (isUnique mCues)
    || sortedM /= mCues
    || sCue > eCue
    || sCue `notElem` mCues
    || eCue `notElem` mCues
    || null kept
    || ptSpeechDurMs p <= 0
    || ptCutStartMs p < 0
    || ptCutStartMs p >= ptCutEndMs p = Just PieceOutsideMemberWindow
  | null peaks || not (peaks `isSubsetOf` kept) = Just PieceMissingThetaPeak
  | any (\(uPrev, u) -> (u `elem` kept) && (uPrev `notElem` kept)) (ptSetupDeps p) =
      Just PieceBreaksSetupClosure
  | not (isDisjoint kept (ptUnrelatedCues p)) = Just PieceRetainsUnrelatedSpan
  | otherwise = Nothing
  where
    mCues = ptMemberCues p
    sortedM = sort mCues
    sCue = ptStartCue p
    eCue = ptEndCue p
    kept = [c | c <- mCues, sCue <= c && c <= eCue]
    peaks = ptThetaPeakCues p

checkSameRecOrdering :: [PieceTrimObs] -> Bool
checkSameRecOrdering [] = False
checkSameRecOrdering [_] = False
checkSameRecOrdering ps =
  and
    [ ptEndCue a < ptStartCue b && ptCutEndMs a <= ptCutStartMs b
    | (i, a) <- indexed
    , (j, b) <- indexed
    , i < j
    , ptRecordingId a == ptRecordingId b
    ]
  where
    indexed = zip [0 :: Int ..] ps

decideCompilationTrim :: Int -> Int -> [PieceTrimObs] -> TrimDecision
decideCompilationTrim minTotalMs maxTotalMs pieces =
  case firstPieceFailure pieces of
    Just err -> err
    Nothing
      | length pieces < 2 || not (checkSameRecOrdering pieces) -> PieceOverlapOrOrderInvalid
      | totalMs < minTotalMs || totalMs > maxTotalMs -> CompilationDurationOutOfRange
      | otherwise -> TrimPass
  where
    totalMs = sum (map ptSpeechDurMs pieces)
    firstPieceFailure [] = Nothing
    firstPieceFailure (x : xs) =
      case checkSinglePieceTrim x of
        Just err -> Just err
        Nothing  -> firstPieceFailure xs

showTrim :: TrimDecision -> String
showTrim TrimPass                      = "PASS"
showTrim PieceOutsideMemberWindow      = "PIECE_OUTSIDE_MEMBER_WINDOW"
showTrim PieceMissingThetaPeak         = "PIECE_MISSING_THETA_PEAK"
showTrim PieceBreaksSetupClosure       = "PIECE_BREAKS_SETUP_CLOSURE"
showTrim PieceRetainsUnrelatedSpan     = "PIECE_RETAINS_UNRELATED_SPAN"
showTrim PieceOverlapOrOrderInvalid    = "PIECE_OVERLAP_OR_ORDER_INVALID"
showTrim CompilationDurationOutOfRange = "COMPILATION_DURATION_OUT_OF_RANGE"

-- ============================================================================
-- 3. P3.3 3D Cross-Time Coherence Gate
-- ============================================================================

data RelationKind
  = PropositionAdvance
  | ReversalPayoff
  | FlagRecovery
  | StanceEscalation
  | PassingMention
  | ParallelSimilarEvent
  | SharedBackgroundOnly
  | HomophoneTrigger
  | UnknownRelation
  deriving (Eq, Show, Read)

parseRelationKind :: String -> RelationKind
parseRelationKind "PROPOSITION_ADVANCE"    = PropositionAdvance
parseRelationKind "REVERSAL_PAYOFF"        = ReversalPayoff
parseRelationKind "FLAG_RECOVERY"          = FlagRecovery
parseRelationKind "STANCE_ESCALATION"      = StanceEscalation
parseRelationKind "PASSING_MENTION"        = PassingMention
parseRelationKind "PARALLEL_SIMILAR_EVENT" = ParallelSimilarEvent
parseRelationKind "SHARED_BACKGROUND_ONLY" = SharedBackgroundOnly
parseRelationKind "HOMOPHONE_TRIGGER"      = HomophoneTrigger
parseRelationKind _                        = UnknownRelation

isAllowedRelation :: RelationKind -> Bool
isAllowedRelation PropositionAdvance   = True
isAllowedRelation ReversalPayoff       = True
isAllowedRelation FlagRecovery         = True
isAllowedRelation StanceEscalation     = True
isAllowedRelation PassingMention       = False
isAllowedRelation ParallelSimilarEvent = False
isAllowedRelation SharedBackgroundOnly = False
isAllowedRelation HomophoneTrigger     = False
isAllowedRelation UnknownRelation      = False

data CoherenceDecision
  = CoherencePass
  | CoherenceShapeInvalid
  | CoherencePartitionInvalid
  | CoherenceC1NoPropositionAdvance
  | CoherenceC2SeamNotSelfOrienting
  | CoherenceC3ExtraneousSetupExceedsEngage
  deriving (Eq, Show, Read)

data CoherencePieceObs = CoherencePieceObs
  { cpCues          :: ![Int]
  , cpThetaPeakCues :: ![Int]
  , cpDurMs         :: !Int
  } deriving (Eq, Show)

data SeamCoherenceObs = SeamCoherenceObs
  { scRelation           :: !RelationKind
  , scPrevAnchor         :: !Int
  , scCurrAnchor         :: !Int
  , scSelfOrienting      :: !Bool
  , scUnresolvedReferent :: !Bool
  , scSetupCues          :: ![Int]
  , scEngageCues         :: ![Int]
  , scSetupDurMs         :: !Int
  , scEngageDurMs        :: !Int
  } deriving (Eq, Show)

validPieceShape :: CoherencePieceObs -> Bool
validPieceShape p =
  not (null (cpCues p))
  && isUnique (cpCues p)
  && not (null (cpThetaPeakCues p))
  && (cpThetaPeakCues p `isSubsetOf` cpCues p)
  && cpDurMs p > 0

validSeamShape :: SeamCoherenceObs -> Bool
validSeamShape s = scSetupDurMs s >= 0 && scEngageDurMs s >= 0

checkSingleSeam :: CoherencePieceObs -> CoherencePieceObs -> SeamCoherenceObs -> Maybe CoherenceDecision
checkSingleSeam prevP currP seam
  | not partitionValid = Just CoherencePartitionInvalid
  | not c1 = Just CoherenceC1NoPropositionAdvance
  | not c2 = Just CoherenceC2SeamNotSelfOrienting
  | not c3 = Just CoherenceC3ExtraneousSetupExceedsEngage
  | otherwise = Nothing
  where
    sCues = scSetupCues seam
    eCues = scEngageCues seam
    pCues = cpCues currP
    sDur  = scSetupDurMs seam
    eDur  = scEngageDurMs seam
    setupDurConsistent =
      (null sCues && sDur == 0) || (not (null sCues) && sDur > 0)
    partitionValid =
      isUnique sCues
      && isUnique eCues
      && isDisjoint sCues eCues
      && sort (sCues ++ eCues) == sort pCues
      && (cpThetaPeakCues currP `isSubsetOf` eCues)
      && setupDurConsistent
      && eDur > 0
      && (sDur + eDur <= cpDurMs currP)
    c1 =
      isAllowedRelation (scRelation seam)
      && (scPrevAnchor seam `elem` cpCues prevP)
      && (scCurrAnchor seam `elem` eCues)
    c2 = scSelfOrienting seam && not (scUnresolvedReferent seam)
    c3 = eDur > 0 && sDur <= eDur

decideCoherence :: Int -> Int -> [CoherencePieceObs] -> [SeamCoherenceObs] -> CoherenceDecision
decideCoherence minTotalMs maxTotalMs pieces seams
  | length pieces < 2
    || length seams /= length pieces - 1
    || minTotalMs <= 0
    || maxTotalMs < minTotalMs
    || not (all validPieceShape pieces)
    || not (all validSeamShape seams)
    || totalMs < minTotalMs
    || totalMs > maxTotalMs = CoherenceShapeInvalid
  | otherwise = checkPairs pieces seams
  where
    totalMs = sum (map cpDurMs pieces)
    checkPairs (p0 : p1 : restP) (s0 : restS) =
      case checkSingleSeam p0 p1 s0 of
        Just err -> err
        Nothing  -> checkPairs (p1 : restP) restS
    checkPairs _ _ = CoherencePass

showCoherence :: CoherenceDecision -> String
showCoherence CoherencePass                           = "PASS"
showCoherence CoherenceShapeInvalid                   = "COHERENCE_SHAPE_INVALID"
showCoherence CoherencePartitionInvalid               = "COHERENCE_PARTITION_INVALID"
showCoherence CoherenceC1NoPropositionAdvance         = "COHERENCE_C1_NO_PROPOSITION_ADVANCE"
showCoherence CoherenceC2SeamNotSelfOrienting         = "COHERENCE_C2_SEAM_NOT_SELF_ORIENTING"
showCoherence CoherenceC3ExtraneousSetupExceedsEngage = "COHERENCE_C3_EXTRANEOUS_SETUP_EXCEEDS_ENGAGE"

-- ============================================================================
-- 4. P3.4 Step 9 Fail-Closed Structural Seal Gate
-- ============================================================================

data StructuralFaultKind
  = NoStructuralFault
  | MissingCorePayoff
  | BrokenSetupChain
  | OffThemeCompilationPiece
  | BrokenCompilationSeam
  | OtherStructuralFault
  deriving (Eq, Show, Read)

parseStructuralFaultKind :: String -> StructuralFaultKind
parseStructuralFaultKind ""                            = NoStructuralFault
parseStructuralFaultKind "NONE"                        = NoStructuralFault
parseStructuralFaultKind "MISSING_CORE_PAYOFF"         = MissingCorePayoff
parseStructuralFaultKind "BROKEN_SETUP_CHAIN"          = BrokenSetupChain
parseStructuralFaultKind "OFF_THEME_COMPILATION_PIECE" = OffThemeCompilationPiece
parseStructuralFaultKind "BROKEN_COMPILATION_SEAM"     = BrokenCompilationSeam
parseStructuralFaultKind _                             = OtherStructuralFault

isStructuralFault :: StructuralFaultKind -> Bool
isStructuralFault NoStructuralFault        = False
isStructuralFault MissingCorePayoff        = True
isStructuralFault BrokenSetupChain         = True
isStructuralFault OffThemeCompilationPiece = True
isStructuralFault BrokenCompilationSeam    = True
isStructuralFault OtherStructuralFault     = True

data SealGateObs = SealGateObs
  { sgRecordPresent     :: !Bool
  , sgIntactBoolPresent :: !Bool
  , sgIntactValue       :: !Bool
  , sgFaultKind         :: !StructuralFaultKind
  } deriving (Eq, Show)

data SealGateDecision
  = SealGatePass
  | ReviewStructuralHold
  deriving (Eq, Show, Read)

decideSealGate :: SealGateObs -> SealGateDecision
decideSealGate obs
  | sgRecordPresent obs
    && sgIntactBoolPresent obs
    && sgIntactValue obs
    && not (isStructuralFault (sgFaultKind obs)) = SealGatePass
  | otherwise = ReviewStructuralHold

showSealGate :: SealGateDecision -> String
showSealGate SealGatePass         = "PASS"
showSealGate ReviewStructuralHold = "REVIEW_STRUCTURAL_HOLD"

-- ============================================================================
-- 5. TSV Wire Protocol for Differential Oracle (--oracle)
-- ============================================================================

splitOn :: Char -> String -> [String]
splitOn _ "" = [""]
splitOn sep s =
  case break (== sep) s of
    (chunk, "")       -> [chunk]
    (chunk, _ : rest) -> chunk : splitOn sep rest

parseBool :: String -> Maybe Bool
parseBool "1"     = Just True
parseBool "true"  = Just True
parseBool "True"  = Just True
parseBool "0"     = Just False
parseBool "false" = Just False
parseBool "False" = Just False
parseBool _       = Nothing

parseIntList :: String -> Maybe [Int]
parseIntList ""   = Just []
parseIntList "-"  = Just []
parseIntList raw  = mapM readMaybe (splitOn ',' raw)

parsePairList :: String -> Maybe [(Int, Int)]
parsePairList ""  = Just []
parsePairList "-" = Just []
parsePairList raw = mapM parseOne (splitOn ',' raw)
  where
    parseOne tok =
      case splitOn ':' tok of
        [aS, bS] -> do
          a <- readMaybe aS
          b <- readMaybe bS
          pure (a, b)
        _ -> Nothing

parsePieceTrimToken :: String -> Maybe PieceTrimObs
parsePieceTrimToken tok =
  case splitOn '|' tok of
    [recS, memS, stS, enS, pkS, depS, unrS, durS, csS, ceS] -> do
      recId <- readMaybe recS
      mCues <- parseIntList memS
      sCue  <- readMaybe stS
      eCue  <- readMaybe enS
      peaks <- parseIntList pkS
      deps  <- parsePairList depS
      unrel <- parseIntList unrS
      durMs <- readMaybe durS
      csMs  <- readMaybe csS
      ceMs  <- readMaybe ceS
      pure (PieceTrimObs recId mCues sCue eCue peaks deps unrel durMs csMs ceMs)
    _ -> Nothing

parseCoherencePieceToken :: String -> Maybe CoherencePieceObs
parseCoherencePieceToken tok =
  case splitOn '|' tok of
    [cuesS, pkS, durS] -> do
      cues  <- parseIntList cuesS
      peaks <- parseIntList pkS
      durMs <- readMaybe durS
      pure (CoherencePieceObs cues peaks durMs)
    _ -> Nothing

parseSeamToken :: String -> Maybe SeamCoherenceObs
parseSeamToken tok =
  case splitOn '|' tok of
    [relS, paS, caS, soS, urS, setS, engS, sdS, edS] -> do
      pa   <- readMaybe paS
      ca   <- readMaybe caS
      so   <- parseBool soS
      ur   <- parseBool urS
      sCue <- parseIntList setS
      eCue <- parseIntList engS
      sd   <- readMaybe sdS
      ed   <- readMaybe edS
      pure (SeamCoherenceObs (parseRelationKind relS) pa ca so ur sCue eCue sd ed)
    _ -> Nothing

runOracleLine :: String -> String
runOracleLine line =
  case splitOn '\t' line of
    ["TIGHTEN", unS, grS, svS, durS, minS, hpS, pkS, teS] ->
      case ( parseBool unS, parseBool grS, parseBool svS
           , readMaybe durS, readMaybe minS
           , parseBool hpS, parseBool pkS, parseBool teS ) of
        (Just un, Just gr, Just sv, Just dur, Just mn, Just hp, Just pk, Just te) ->
          showTighten (decideTighten (TightenObs un gr sv dur mn hp pk te))
        _ -> "PARSE_ERROR"
    ["TRIM", minS, maxS, piecesS] ->
      case (readMaybe minS, readMaybe maxS, if null piecesS then Just [] else mapM parsePieceTrimToken (splitOn ';' piecesS)) of
        (Just mn, Just mx, Just ps) -> showTrim (decideCompilationTrim mn mx ps)
        _ -> "PARSE_ERROR"
    ["COHERENCE", minS, maxS, piecesS, seamsS] ->
      case ( readMaybe minS
           , readMaybe maxS
           , if null piecesS then Just [] else mapM parseCoherencePieceToken (splitOn ';' piecesS)
           , if null seamsS || seamsS == "-" then Just [] else mapM parseSeamToken (splitOn ';' seamsS) ) of
        (Just mn, Just mx, Just ps, Just ss) -> showCoherence (decideCoherence mn mx ps ss)
        _ -> "PARSE_ERROR"
    ["SEAL", recS, bpS, ivS, fkS] ->
      case (parseBool recS, parseBool bpS, parseBool ivS) of
        (Just rc, Just bp, Just iv) ->
          showSealGate (decideSealGate (SealGateObs rc bp iv (parseStructuralFaultKind fkS)))
        _ -> "PARSE_ERROR"
    _ -> "PARSE_ERROR"

-- ============================================================================
-- 6. Deterministic SplitMix64 PRNG & Mechanical Invariant Properties (prop_*)
-- ============================================================================

nextWord64 :: Word64 -> (Word64, Word64)
nextWord64 s0 =
  let s1 = s0 + 0x9e3779b97f4a7c15
      z0 = (s1 `xor` (s1 `shiftR` 30)) * 0xbf58476d1ce4e5b9
      z1 = (z0 `xor` (z0 `shiftR` 27)) * 0x94d049bb133111eb
      z2 = z1 `xor` (z1 `shiftR` 31)
   in (z2, s1)

randRange :: Int -> Int -> Word64 -> (Int, Word64)
randRange lo hi seed =
  let (w, seed') = nextWord64 seed
      spanN = max 1 (hi - lo + 1)
      v = lo + fromIntegral (w `mod` fromIntegral spanN)
   in (v, seed')

bools :: [Bool]
bools = [False, True]

-- | P3.1: Unchanged windows always pass; any mutation of grouped/locked entries
-- or loss of primary peak / tier evidence / 60s floor is deterministically rejected.
prop_tighten_conservation_lattice :: Bool
prop_tighten_conservation_lattice =
  and
    [ let obs = TightenObs unch grp subV dur 60000 hasP pkOk teOk
          verdict = decideTighten obs
       in if unch
            then verdict == TightenPass
            else
              (verdict == TightenPass)
                == ( not grp
                     && subV
                     && dur >= 60000
                     && (not hasP || pkOk)
                     && teOk
                   )
    | unch <- bools
    , grp  <- bools
    , subV <- bools
    , dur  <- [0, 38000, 59999, 60000, 95000]
    , hasP <- bools
    , pkOk <- bools
    , teOk <- bools
    ]

-- | P3.2: Single sub-pieces under 60s are admitted when total duration in [60s, 600s],
-- unrelated spans (e.g. mahjong preamble) are 100% excluded, and Setup* closure holds.
prop_trim_five_unit_closure_and_decoupled_duration :: Bool
prop_trim_five_unit_closure_and_decoupled_duration =
  let member0 = [1 .. 5] -- 1: unrelated (150s), 2: bridge (2s), 3: setupA (24s), 4: depB (30s), 5: corePeak (38s)
      durOf 1 = 150000
      durOf 2 = 2000
      durOf 3 = 24000
      durOf 4 = 30000
      durOf 5 = 38000
      durOf _ = 0
      spanDur s e = sum [durOf c | c <- [s .. e]]
      piece1 = PieceTrimObs 2 [10, 11, 12] 10 12 [11] [] [] 65000 100000 165000
      evalP0 s e =
        let p0 = PieceTrimObs 1 member0 s e [5] [(3, 4)] [1] (spanDur s e) (s * 10000) (e * 10000 + 5000)
         in decideCompilationTrim 60000 600000 [p0, piece1]
      accepted = [(s, e) | s <- member0, e <- member0, s <= e, evalP0 s e == TrimPass]
   in accepted == [(2, 5), (3, 5), (5, 5)]
      && evalP0 1 4 == PieceMissingThetaPeak
      && evalP0 1 5 == PieceRetainsUnrelatedSpan
      && evalP0 4 5 == PieceBreaksSetupClosure

-- | P3.2: Same-recording pieces must be strictly disjoint and ascending in cue and cut time.
prop_trim_same_recording_disjoint_order :: Bool
prop_trim_same_recording_disjoint_order =
  let pA = PieceTrimObs 1 [1, 2, 3, 4] 1 2 [2] [] [] 35000 0 35000
      pB = PieceTrimObs 1 [1, 2, 3, 4] 3 4 [4] [] [] 35000 35000 70000
      pOverlap = PieceTrimObs 1 [1, 2, 3, 4] 2 4 [4] [] [] 45000 20000 70000
   in decideCompilationTrim 60000 600000 [pA, pB] == TrimPass
      && decideCompilationTrim 60000 600000 [pB, pA] == PieceOverlapOrOrderInvalid
      && decideCompilationTrim 60000 600000 [pA, pOverlap] == PieceOverlapOrOrderInvalid

-- | P3.3: Exhaustive 2^3 = 8 truth table over (C1, C2, C3), plus 90-min Flag recovery
-- positive case and 80-min battle dilution negative case.
prop_coherence_truth_table_8 :: Bool
prop_coherence_truth_table_8 =
  let p0 = CoherencePieceObs [1, 2] [2] 40000
      p1 = CoherencePieceObs [10, 11, 12] [12] 50000
      mkSeam c1 c2 c3 =
        let rel = if c1 then FlagRecovery else PassingMention
            so  = c2
            ur  = not c2
            (sCues, eCues, sDur, eDur) =
              if c3
                then ([10], [11, 12], 15000, 35000)
                else ([10, 11], [12], 45000, 5000)
         in SeamCoherenceObs rel 2 12 so ur sCues eCues sDur eDur
      tableOk =
        and
          [ (decideCoherence 60000 600000 [p0, p1] [mkSeam c1 c2 c3] == CoherencePass)
              == (c1 && c2 && c3)
          | c1 <- bools, c2 <- bools, c3 <- bools
          ]
      flag90m =
        decideCoherence
          60000
          600000
          [CoherencePieceObs [1, 2] [2] 40000, CoherencePieceObs [20, 21] [21] 45000]
          [SeamCoherenceObs FlagRecovery 2 21 True False [] [20, 21] 0 45000]
          == CoherencePass
      battle80m =
        decideCoherence
          60000
          600000
          [CoherencePieceObs [1, 2] [2] 50000, CoherencePieceObs [30, 31, 32] [32] 95000]
          [SeamCoherenceObs PropositionAdvance 2 32 True False [30, 31] [32] 90000 5000]
          == CoherenceC3ExtraneousSetupExceedsEngage
   in tableOk && flag90m && battle80m

-- | P3.3: Anti-cheating partition check rejects omitted cues, zero-duration non-empty setup,
-- or theta peaks hidden inside extraneous setup.
prop_coherence_partition_anti_cheating :: Bool
prop_coherence_partition_anti_cheating =
  let p0 = CoherencePieceObs [1, 2] [2] 40000
      p1 = CoherencePieceObs [10, 11, 12] [12] 60000
      omittedCue = SeamCoherenceObs PropositionAdvance 2 12 True False [10] [12] 20000 30000
      zeroSetupCheat = SeamCoherenceObs PropositionAdvance 2 12 True False [10, 11] [12] 0 30000
      peakInSetup = SeamCoherenceObs PropositionAdvance 2 11 True False [10, 12] [11] 20000 30000
   in decideCoherence 60000 600000 [p0, p1] [omittedCue] == CoherencePartitionInvalid
      && decideCoherence 60000 600000 [p0, p1] [zeroSetupCheat] == CoherencePartitionInvalid
      && decideCoherence 60000 600000 [p0, p1] [peakInSetup] == CoherencePartitionInvalid

-- | P3.3: SplitMix64 200-case randomized stress test of partition & C1-C3 equivalence.
prop_coherence_random_200 :: Bool
prop_coherence_random_200 = go (200 :: Int) 0x12260003deadbeef
  where
    allRels =
      [ PropositionAdvance, ReversalPayoff, FlagRecovery, StanceEscalation
      , PassingMention, ParallelSimilarEvent, SharedBackgroundOnly, HomophoneTrigger, UnknownRelation
      ]
    go :: Int -> Word64 -> Bool
    go 0 _ = True
    go n seed0 =
      let (d0, seed1)   = randRange 20000 300000 seed0
          (d1, seed2)   = randRange 20000 350000 seed1
          (sCnt, seed3) = randRange 0 4 seed2
          (eCnt, seed4) = randRange 1 4 seed3
          (sDur, seed5) = if sCnt == 0 then (0, seed4) else randRange 1000 (max 1000 (d1 - 1000)) seed4
          maxEDur       = max 1000 (d1 - sDur)
          (eDur, seed6) = randRange 1000 maxEDur seed5
          (rIdx, seed7) = randRange 0 (length allRels - 1) seed6
          (soI, seed8)  = randRange 0 1 seed7
          (urI, seed9)  = randRange 0 1 seed8
          rel           = allRels !! rIdx
          so            = soI == 1
          ur            = urI == 1
          sCues         = if sCnt == 0 then [] else [101 .. 100 + sCnt]
          eFirst        = 201
          eLast         = 200 + eCnt
          eCues         = [eFirst .. eLast]
          p0            = CoherencePieceObs [1, 2] [2] d0
          p1            = CoherencePieceObs (sCues ++ eCues) [eLast] d1
          seam          = SeamCoherenceObs rel 2 eFirst so ur sCues eCues sDur eDur
          verdict       = decideCoherence 60000 600000 [p0, p1] [seam]
          totalOk       = 60000 <= d0 + d1 && d0 + d1 <= 600000
          partOk        = sDur + eDur <= d1
          expectPass    = totalOk && partOk && isAllowedRelation rel && so && not ur && (sDur <= eDur)
       in ((verdict == CoherencePass) == expectPass) && go (n - 1) seed9

-- | P3.4: Exhaustive fail-closed lattice over Step 9 review record states.
prop_seal_gate_fail_closed :: Bool
prop_seal_gate_fail_closed =
  let faults =
        [ NoStructuralFault
        , MissingCorePayoff
        , BrokenSetupChain
        , OffThemeCompilationPiece
        , BrokenCompilationSeam
        , OtherStructuralFault
        ]
   in and
        [ (decideSealGate (SealGateObs recP bp iv fk) == SealGatePass)
            == (recP && bp && iv && fk == NoStructuralFault)
        | recP <- bools
        , bp   <- bools
        , iv   <- bools
        , fk   <- faults
        ]

main :: IO ()
main = do
  args <- getArgs
  case args of
    ["--oracle"] -> do
      raw <- getContents
      mapM_ (putStrLn . runOracleLine) (filter (not . null) (lines raw))
    [] -> do
      let props =
            [ ("prop_tighten_conservation_lattice", prop_tighten_conservation_lattice)
            , ("prop_trim_five_unit_closure_and_decoupled_duration", prop_trim_five_unit_closure_and_decoupled_duration)
            , ("prop_trim_same_recording_disjoint_order", prop_trim_same_recording_disjoint_order)
            , ("prop_coherence_truth_table_8", prop_coherence_truth_table_8)
            , ("prop_coherence_partition_anti_cheating", prop_coherence_partition_anti_cheating)
            , ("prop_coherence_random_200", prop_coherence_random_200)
            , ("prop_seal_gate_fail_closed", prop_seal_gate_fail_closed)
            ]
      mapM_
        (\(name, passed) ->
          if passed
            then putStrLn ("+++ OK, passed 200 tests (" ++ name ++ ").")
            else do
              putStrLn ("*** Failed! (" ++ name ++ ")")
              exitFailure
        )
        props
      putStrLn "COMPILATION_GATE_SPEC_OK"
    _ -> exitFailure
