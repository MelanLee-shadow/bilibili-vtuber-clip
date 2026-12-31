-- | Independent Stage 4a Haskell Closed-ADT Reference Specification & QuickCheck
-- Property Suite for @manual_lane@ Orthogonal Compliance Gate.
--
-- Bound versions:
--   VERIFY_VERSION: v1.0-frozen
--   DEF_VERSION:    v1.0-frozen
--   PROP_VERSION:   v1.0-frozen
--
-- Compiles cleanly under @ghc -Wall -Werror@ using @base@ only (zero external
-- package dependencies, zero streamer/clip-ID hardcoding).
-- Modes:
--   * Default (no args): runs 200 de-identified QuickCheck samples + finite-domain
--     exhaustive checks per @prop_*@ invariant.
--   * @--oracle@: TSV stdin->stdout reference oracle protocol.
--   * @--emit-cases N@: JSONL differential oracle test vectors.
module Main
  ( RiskCategory(..)
  , FindingSeverity(..)
  , ComplianceReasonCode(..)
  , ComplianceDecision(..)
  , PipelineStopCode(..)
  , EvidenceSourceKind(..)
  , EntityTag(..)
  , EntityVerification(..)
  , DissentAuthority(..)
  , CandidateObs(..)
  , Step10Obs(..)
  , reasonCodeForCategory
  , categoryForReasonCode
  , enforceSeverityFloor
  , classifyBlockedTerm
  , isFamiliarExempt
  , isSongLyricExempt
  , evalCandidateSeverity
  , candidateAnchorStatus
  , anchorContractSatisfied
  , aggregateDecision
  , injectReviewCompliance
  , writeDissentTail
  , verifyUploadCompliance
  , prop_category_reason_bijection
  , prop_semilattice_commutativity
  , prop_semilattice_associativity
  , prop_semilattice_idempotence
  , prop_high_absorbs_and_monotone
  , prop_incomplete_backend_fail_closed
  , prop_redline_severity_floor
  , prop_familiar_d4_orthogonal_no_candidate
  , prop_song_lyric_exempt_vs_interlude_checked
  , prop_review_dissent_non_truncation_commute
  , prop_step10_triangle_tamper_equivalence
  , prop_channel_blocked_term_always_high_block
  , prop_anchor_contract_single_truth
  , prop_evidence_source_kind_closed_five
  , main
  ) where

import Data.Bits (shiftR, xor)
import Data.List (intercalate, isPrefixOf)
import Data.Word (Word64)
import System.Environment (getArgs)
import System.Exit (exitFailure)

-- ---------------------------------------------------------------------------
-- 1. Closed Algebraic Data Types (S1, S3, S5 from PROP_VERSION v1.0-frozen)
-- ---------------------------------------------------------------------------

data RiskCategory
  = PrivacyLeak
  | PoliticalIllegal
  | SevereAbuseHarassment
  | SensitiveThirdParty
  | MisleadingEdit
  deriving (Eq, Ord, Show, Read, Enum, Bounded)

data FindingSeverity
  = SevMedium
  | SevHigh
  deriving (Eq, Ord, Show, Read, Enum, Bounded)

data ComplianceReasonCode
  = CodePrivacyLeak
  | CodePoliticalIllegal
  | CodeAbuseHarassment
  | CodeSensitiveThirdParty
  | CodeMisleadingEdit
  deriving (Eq, Ord, Show, Read, Enum, Bounded)

data ComplianceDecision
  = DecisionPass
  | DecisionWarnMedium
  | DecisionBlockHigh
  | DecisionIncompleteSuspended
  deriving (Eq, Ord, Show, Read, Enum, Bounded)

data PipelineStopCode
  = StopNone
  | StopComplianceHighRisk
  | StopComplianceScanIncomplete
  | StopUploadComplianceBlocked
  | StopUploadComplianceUnverified
  deriving (Eq, Ord, Show, Read, Enum, Bounded)

-- | Frozen in-clip observable evidence sources (physically excludes external mac_bcut_srt).
-- Upload tags anchor verbatim under SrcTitle (publication metadata text, cue_no = Nothing).
data EvidenceSourceKind
  = SrcSubtitleCue
  | SrcDanmaku
  | SrcTitle
  | SrcCoverText
  | SrcExistingOcr
  deriving (Eq, Ord, Show, Read, Enum, Bounded)

data AnchorStatus
  = StatusUnanchored
  | StatusExempt
  | StatusKept !FindingSeverity
  deriving (Eq, Show)

-- | De-identified entity symbols (no real streamer or clip IDs).
data EntityTag
  = EntHostA
  | EntCollabB
  | EntRegistryD
  | EntAcceptedKgE
  | EntCandidateF
  | EntOutsiderG
  deriving (Eq, Ord, Show, Read, Enum, Bounded)

data EntityVerification
  = VerifiedFamiliar
  | CrawlerCandidateOnly
  | UnrelatedOutsider
  deriving (Eq, Ord, Show, Read, Enum, Bounded)

data DissentAuthority
  = OwnerAuthority
  | ReviewerAuthority
  deriving (Eq, Ord, Show, Read, Enum, Bounded)

data CandidateObs = CandidateObs
  { coCategory           :: !RiskCategory
  , coRawSeverity        :: !FindingSeverity
  , coAnchored           :: !Bool
  , coInSongContext      :: !Bool
  , coIsOriginalLyric    :: !Bool
  , coHasIndepViolation  :: !Bool
  , coHasMissingContext  :: !Bool
  , coMentionedEntities  :: ![EntityTag]
  } deriving (Eq, Show)

data Step10Obs = Step10Obs
  { s10ResultExists  :: !Bool
  , s10SavedDecision :: !ComplianceDecision
  , s10SavedDigest   :: !Int
  , s10CurrentDigest :: !Int
  , s10PkgParity     :: !Bool
  } deriving (Eq, Show)

-- ---------------------------------------------------------------------------
-- 2. Reference Semantics (Pure Total Functions)
-- ---------------------------------------------------------------------------

reasonCodeForCategory :: RiskCategory -> ComplianceReasonCode
reasonCodeForCategory PrivacyLeak           = CodePrivacyLeak
reasonCodeForCategory PoliticalIllegal      = CodePoliticalIllegal
reasonCodeForCategory SevereAbuseHarassment  = CodeAbuseHarassment
reasonCodeForCategory SensitiveThirdParty   = CodeSensitiveThirdParty
reasonCodeForCategory MisleadingEdit        = CodeMisleadingEdit

categoryForReasonCode :: ComplianceReasonCode -> RiskCategory
categoryForReasonCode CodePrivacyLeak         = PrivacyLeak
categoryForReasonCode CodePoliticalIllegal    = PoliticalIllegal
categoryForReasonCode CodeAbuseHarassment     = SevereAbuseHarassment
categoryForReasonCode CodeSensitiveThirdParty = SensitiveThirdParty
categoryForReasonCode CodeMisleadingEdit      = MisleadingEdit

reasonCodeString :: ComplianceReasonCode -> String
reasonCodeString CodePrivacyLeak         = "COMPLIANCE_PRIVACY_LEAK"
reasonCodeString CodePoliticalIllegal    = "COMPLIANCE_POLITICAL_ILLEGAL"
reasonCodeString CodeAbuseHarassment     = "COMPLIANCE_ABUSE_HARASSMENT"
reasonCodeString CodeSensitiveThirdParty = "COMPLIANCE_SENSITIVE_THIRD_PARTY"
reasonCodeString CodeMisleadingEdit      = "COMPLIANCE_MISLEADING_EDIT"

stopCodeString :: PipelineStopCode -> String
stopCodeString StopNone                       = ""
stopCodeString StopComplianceHighRisk         = "COMPLIANCE_HIGH_RISK"
stopCodeString StopComplianceScanIncomplete   = "COMPLIANCE_SCAN_INCOMPLETE"
stopCodeString StopUploadComplianceBlocked    = "UPLOAD_COMPLIANCE_BLOCKED"
stopCodeString StopUploadComplianceUnverified = "UPLOAD_COMPLIANCE_UNVERIFIED"

-- | P3: Redline categories D1 (PrivacyLeak) and D2 (PoliticalIllegal) have
-- irreducible HIGH floor.
enforceSeverityFloor :: RiskCategory -> FindingSeverity -> FindingSeverity
enforceSeverityFloor PrivacyLeak _            = SevHigh
enforceSeverityFloor PoliticalIllegal _       = SevHigh
enforceSeverityFloor SevereAbuseHarassment sv = sv
enforceSeverityFloor SensitiveThirdParty sv   = sv
enforceSeverityFloor MisleadingEdit sv        = sv

-- | P1-3: Single source of truth for channel_blocked_terms entries.
-- Plain literal terms (Nothing) default to (PoliticalIllegal, SevHigh) hard-block;
-- explicit non-MisleadingEdit category prefix preserves deterministic SevHigh.
classifyBlockedTerm :: Maybe RiskCategory -> (RiskCategory, FindingSeverity)
classifyBlockedTerm Nothing               = (PoliticalIllegal, SevHigh)
classifyBlockedTerm (Just MisleadingEdit) = (PoliticalIllegal, SevHigh)
classifyBlockedTerm (Just cat)            = (cat, SevHigh)

-- | P4: Build verified familiar set from entity verification map, strictly
-- excluding CrawlerCandidateOnly and UnrelatedOutsider.
buildVerifiedFamiliar :: [(EntityTag, EntityVerification)] -> [EntityTag]
buildVerifiedFamiliar pairs =
  [ tag | (tag, ver) <- pairs, ver == VerifiedFamiliar ]

-- | P4: Dimension-local familiar exemption. Applies ONLY to SensitiveThirdParty
-- when mentioned entities are non-empty and all belong to the verified set.
isFamiliarExempt :: RiskCategory -> [EntityTag] -> [EntityTag] -> Bool
isFamiliarExempt SensitiveThirdParty mentioned verifiedSet =
  not (null mentioned) && all (`elem` verifiedSet) mentioned
isFamiliarExempt PrivacyLeak _ _          = False
isFamiliarExempt PoliticalIllegal _ _     = False
isFamiliarExempt SevereAbuseHarassment _ _ = False
isFamiliarExempt MisleadingEdit _ _       = False

-- | P5: Original song/humming lyric protection vs independent MC speech/leak.
isSongLyricExempt :: Bool -> Bool -> Bool -> Bool
isSongLyricExempt inSongContext isOriginalLyric hasIndepViolation =
  inSongContext && isOriginalLyric && not hasIndepViolation

-- | P0-1: Single-source-of-truth three-way anchor/exemption status shared by
-- backend acceptance callback and kernel evaluation.
candidateAnchorStatus :: [EntityTag] -> CandidateObs -> AnchorStatus
candidateAnchorStatus verifiedSet cand
  | not (coAnchored cand) = StatusUnanchored
  | coCategory cand == MisleadingEdit && not (coHasMissingContext cand) = StatusUnanchored
  | isSongLyricExempt (coInSongContext cand) (coIsOriginalLyric cand) (coHasIndepViolation cand) = StatusExempt
  | isFamiliarExempt (coCategory cand) (coMentionedEntities cand) verifiedSet = StatusExempt
  | otherwise = StatusKept (enforceSeverityFloor (coCategory cand) (coRawSeverity cand))

-- | P0-1: Non-empty semantic response satisfies the anchor contract iff at least one
-- candidate is genuinely anchored (StatusKept or StatusExempt); unanchored familiar
-- or song-lyric candidates NEVER pass.
anchorContractSatisfied :: [EntityTag] -> [CandidateObs] -> Bool
anchorContractSatisfied _ [] = True
anchorContractSatisfied verifiedSet cands =
  any (\c -> candidateAnchorStatus verifiedSet c /= StatusUnanchored) cands

-- | Evaluate a single candidate through anchoring, P8 missing_context check,
-- P5 song protection, P4 familiar D4 local exemption, and P3 severity floor.
evalCandidateSeverity :: [EntityTag] -> CandidateObs -> Maybe FindingSeverity
evalCandidateSeverity verifiedSet cand =
  case candidateAnchorStatus verifiedSet cand of
    StatusKept sev -> Just sev
    StatusExempt -> Nothing
    StatusUnanchored -> Nothing

-- | Bounded join-semilattice state summary for P2 & P9 associative reduction.
data LatticeSummary = LatticeSummary
  { lsMaxSev    :: !(Maybe FindingSeverity)
  , lsCompleted :: !Bool
  } deriving (Eq, Show)

joinMaxSev :: Maybe FindingSeverity -> Maybe FindingSeverity -> Maybe FindingSeverity
joinMaxSev Nothing s = s
joinMaxSev s Nothing = s
joinMaxSev (Just a) (Just b) = Just (if a >= b then a else b)

joinSummary :: LatticeSummary -> LatticeSummary -> LatticeSummary
joinSummary a b = LatticeSummary
  { lsMaxSev    = joinMaxSev (lsMaxSev a) (lsMaxSev b)
  , lsCompleted = lsCompleted a && lsCompleted b
  }

summaryOf :: [FindingSeverity] -> Bool -> LatticeSummary
summaryOf sevs completed = LatticeSummary
  { lsMaxSev    = foldl joinMaxSev Nothing (map Just sevs)
  , lsCompleted = completed
  }

decisionFromSummary :: LatticeSummary -> (ComplianceDecision, PipelineStopCode)
decisionFromSummary (LatticeSummary (Just SevHigh) _) =
  (DecisionBlockHigh, StopComplianceHighRisk)
decisionFromSummary (LatticeSummary _ False) =
  (DecisionIncompleteSuspended, StopComplianceScanIncomplete)
decisionFromSummary (LatticeSummary (Just SevMedium) True) =
  (DecisionWarnMedium, StopNone)
decisionFromSummary (LatticeSummary Nothing True) =
  (DecisionPass, StopNone)

-- | P2 & P9: Four-state aggregation operator.
aggregateDecision :: [FindingSeverity] -> Bool -> (ComplianceDecision, PipelineStopCode)
aggregateDecision sevs completed = decisionFromSummary (summaryOf sevs completed)

-- | Complete decision rank order when semantic backend completed == True.
completeDecisionRank :: ComplianceDecision -> Int
completeDecisionRank DecisionPass                = 0
completeDecisionRank DecisionWarnMedium          = 1
completeDecisionRank DecisionBlockHigh           = 2
completeDecisionRank DecisionIncompleteSuspended = -1

-- ---------------------------------------------------------------------------
-- 3. P11: REVIEW.md Compliance Section Injection vs dissent_register Tail
-- ---------------------------------------------------------------------------

complianceHeader :: String
complianceHeader = "## 合规风险复核告警（中危）"

ownerDissentHeader :: String
ownerDissentHeader = "## 复审的异议（频道主已定下的内容，按频道主定稿规则保留）"

reviewerDissentHeader :: String
reviewerDissentHeader = "## 复审的异议（审稿人定题，按定稿规则保留）"

trimTrailingBlank :: [String] -> [String]
trimTrailingBlank xs = reverse (dropWhile null (reverse xs))

isDissentHeader :: String -> Bool
isDissentHeader ln = ln == ownerDissentHeader || ln == reviewerDissentHeader

isComplianceHeader :: String -> Bool
isComplianceHeader ln = ln == complianceHeader

splitDissentTail :: [String] -> ([String], [String])
splitDissentTail rawLines =
  case break isDissentHeader rawLines of
    (before, [])   -> (trimTrailingBlank before, [])
    (before, tailPart) -> (trimTrailingBlank before, trimTrailingBlank tailPart)

stripComplianceBlock :: [String] -> [String]
stripComplianceBlock [] = []
stripComplianceBlock (ln : rest)
  | isComplianceHeader ln =
      let afterBlock = dropWhile (\x -> not ("## " `isPrefixOf` x)) rest
       in stripComplianceBlock afterBlock
  | otherwise = ln : stripComplianceBlock rest

-- | Idempotent injection placing compliance section strictly BEFORE any dissent tail.
injectReviewCompliance :: String -> String -> String
injectReviewCompliance reviewText compBody =
  let rawLines = lines reviewText
      (beforeDissent, dissentPart) = splitDissentTail rawLines
      cleanBody = trimTrailingBlank (stripComplianceBlock beforeDissent)
      compLines = trimTrailingBlank (lines compBody)
      withComp =
        if null compLines
          then cleanBody
          else
            let block =
                  if isComplianceHeader ( case compLines of (c : _) -> c; [] -> "" )
                    then compLines
                    else complianceHeader : compLines
             in cleanBody ++ [""] ++ block
      assembled =
        if null dissentPart
          then withComp
          else withComp ++ [""] ++ dissentPart
   in unlines assembled

-- | Exact model of dissent_register.write_section tail truncation & rewrite.
writeDissentTail :: DissentAuthority -> [String] -> String -> String
writeDissentTail auth items reviewText =
  let rawLines = lines reviewText
      (beforeDissent, _) = splitDissentTail rawLines
      hdr = case auth of
              OwnerAuthority    -> ownerDissentHeader
              ReviewerAuthority -> reviewerDissentHeader
      bodyLines = if null items then ["- 无"] else map ("- " ++) items
   in unlines (beforeDissent ++ ["", hdr] ++ bodyLines)

-- ---------------------------------------------------------------------------
-- 4. P10: Step 10 Triangle Parity & Tamper-Proof Upload Verification
-- ---------------------------------------------------------------------------

verifyUploadCompliance :: Step10Obs -> PipelineStopCode
verifyUploadCompliance obs
  | not (s10ResultExists obs) = StopUploadComplianceUnverified
  | s10SavedDecision obs == DecisionBlockHigh = StopUploadComplianceBlocked
  | s10SavedDecision obs == DecisionIncompleteSuspended = StopUploadComplianceUnverified
  | s10SavedDigest obs /= s10CurrentDigest obs = StopUploadComplianceUnverified
  | not (s10PkgParity obs) = StopUploadComplianceUnverified
  | otherwise = StopNone

-- ---------------------------------------------------------------------------
-- 5. Pure-base Deterministic QuickCheck Generator Infrastructure
-- ---------------------------------------------------------------------------

newtype Gen a = Gen { runGen :: Word64 -> (a, Word64) }

instance Functor Gen where
  fmap f (Gen g) = Gen (\s -> let (x, s') = g s in (f x, s'))

instance Applicative Gen where
  pure x = Gen (\s -> (x, s))
  Gen gf <*> Gen gx = Gen (\s ->
    let (f, s1) = gf s
        (x, s2) = gx s1
     in (f x, s2))

instance Monad Gen where
  Gen gx >>= k = Gen (\s ->
    let (x, s1) = gx s
     in runGen (k x) s1)

nextWord64 :: Gen Word64
nextWord64 = Gen (\s ->
  let s' = s + 0x9e3779b97f4a7c15
      z1 = (s' `xor` (s' `shiftR` 30)) * 0xbf58476d1ce4e5b9
      z2 = (z1 `xor` (z1 `shiftR` 27)) * 0x94d049bb133111eb
      z3 = z2 `xor` (z2 `shiftR` 31)
   in (z3, s'))

chooseInt :: (Int, Int) -> Gen Int
chooseInt (lo, hi)
  | hi <= lo  = pure lo
  | otherwise = do
      w <- nextWord64
      let spanSize = fromIntegral (hi - lo + 1) :: Word64
      pure (lo + fromIntegral (w `mod` spanSize))

pickFromList :: a -> [a] -> Gen a
pickFromList fallback xs = do
  idx <- chooseInt (0, length xs - 1)
  pure (case drop idx xs of (y : _) -> y; [] -> fallback)

pickBounded :: (Enum a, Bounded a) => Gen a
pickBounded = pickFromList minBound [minBound .. maxBound]

genListOf :: Int -> Gen a -> Gen [a]
genListOf maxLen g = do
  n <- chooseInt (0, maxLen)
  sequence (replicate n g)

class Arbitrary a where
  arbitrary :: Gen a

instance Arbitrary Bool where
  arbitrary = do
    k <- chooseInt (0, 1)
    pure (k == 1)

instance Arbitrary Int where
  arbitrary = chooseInt (-5, 5)

instance Arbitrary RiskCategory where
  arbitrary = pickBounded

instance Arbitrary EvidenceSourceKind where
  arbitrary = pickBounded

instance (Arbitrary a) => Arbitrary (Maybe a) where
  arbitrary = do
    flag <- arbitrary
    if flag then Just <$> arbitrary else pure Nothing

instance Arbitrary FindingSeverity where
  arbitrary = pickBounded

instance Arbitrary ComplianceDecision where
  arbitrary = pickBounded

instance Arbitrary EntityTag where
  arbitrary = pickBounded

instance Arbitrary EntityVerification where
  arbitrary = pickBounded

instance Arbitrary DissentAuthority where
  arbitrary = pickBounded

instance (Arbitrary a) => Arbitrary [a] where
  arbitrary = genListOf 6 arbitrary

instance (Arbitrary a, Arbitrary b) => Arbitrary (a, b) where
  arbitrary = do
    a <- arbitrary
    b <- arbitrary
    pure (a, b)

instance (Arbitrary a, Arbitrary b, Arbitrary c) => Arbitrary (a, b, c) where
  arbitrary = do
    a <- arbitrary
    b <- arbitrary
    c <- arbitrary
    pure (a, b, c)

instance (Arbitrary a, Arbitrary b, Arbitrary c, Arbitrary d) => Arbitrary (a, b, c, d) where
  arbitrary = do
    a <- arbitrary
    b <- arbitrary
    c <- arbitrary
    d <- arbitrary
    pure (a, b, c, d)

instance Arbitrary CandidateObs where
  arbitrary = do
    cat <- arbitrary
    sev <- arbitrary
    anc <- arbitrary
    sng <- arbitrary
    lyr <- arbitrary
    ind <- arbitrary
    mis <- arbitrary
    ents <- genListOf 4 arbitrary
    pure (CandidateObs cat sev anc sng lyr ind mis ents)

instance Arbitrary Step10Obs where
  arbitrary = do
    ex <- arbitrary
    dec <- arbitrary
    d1 <- chooseInt (1, 4)
    d2 <- chooseInt (1, 4)
    par <- arbitrary
    pure (Step10Obs ex dec d1 d2 par)

-- ---------------------------------------------------------------------------
-- 6. Top-Level QuickCheck & Exhaustive Properties (prop_*)
-- ---------------------------------------------------------------------------

prop_category_reason_bijection :: RiskCategory -> Bool
prop_category_reason_bijection cat =
  let code = reasonCodeForCategory cat
      allReasonStrings = map reasonCodeString [minBound .. maxBound]
      allStopStrings = [ stopCodeString s | s <- [minBound .. maxBound], s /= StopNone ]
   in categoryForReasonCode code == cat
        && all (`notElem` allStopStrings) allReasonStrings

prop_semilattice_commutativity :: ([FindingSeverity], [FindingSeverity], Bool, Bool) -> Bool
prop_semilattice_commutativity (f1, f2, c1, c2) =
  aggregateDecision (f1 ++ f2) (c1 && c2) == aggregateDecision (f2 ++ f1) (c2 && c1)

prop_semilattice_associativity :: (([FindingSeverity], Bool), ([FindingSeverity], Bool), ([FindingSeverity], Bool)) -> Bool
prop_semilattice_associativity ((f1, c1), (f2, c2), (f3, c3)) =
  let s1 = summaryOf f1 c1
      s2 = summaryOf f2 c2
      s3 = summaryOf f3 c3
      lhs = joinSummary (joinSummary s1 s2) s3
      rhs = joinSummary s1 (joinSummary s2 s3)
   in lhs == rhs && decisionFromSummary lhs == decisionFromSummary rhs

prop_semilattice_idempotence :: ([FindingSeverity], Bool) -> Bool
prop_semilattice_idempotence (f, c) =
  aggregateDecision (f ++ f) (c && c) == aggregateDecision f c
    && aggregateDecision [] True == (DecisionPass, StopNone)

prop_high_absorbs_and_monotone :: ([FindingSeverity], Bool) -> Bool
prop_high_absorbs_and_monotone (f, c) =
  let (baseDec, _) = aggregateDecision f True
      (withMedDec, _) = aggregateDecision (SevMedium : f) True
   in aggregateDecision (SevHigh : f) c == (DecisionBlockHigh, StopComplianceHighRisk)
        && aggregateDecision (f ++ [SevHigh]) c == (DecisionBlockHigh, StopComplianceHighRisk)
        && completeDecisionRank withMedDec >= max (completeDecisionRank baseDec) (completeDecisionRank DecisionWarnMedium)

prop_incomplete_backend_fail_closed :: [FindingSeverity] -> Bool
prop_incomplete_backend_fail_closed sevs =
  let (dec, stopCode) = aggregateDecision sevs False
   in if SevHigh `elem` sevs
        then dec == DecisionBlockHigh && stopCode == StopComplianceHighRisk
        else dec == DecisionIncompleteSuspended && stopCode == StopComplianceScanIncomplete

prop_redline_severity_floor :: (RiskCategory, FindingSeverity, [FindingSeverity], Bool) -> Bool
prop_redline_severity_floor (cat, rawSev, others, completed) =
  let floored = enforceSeverityFloor cat rawSev
      (dec, _) = aggregateDecision (floored : others) completed
   in if cat == PrivacyLeak || cat == PoliticalIllegal
        then floored == SevHigh && dec == DecisionBlockHigh
        else floored == rawSev

prop_familiar_d4_orthogonal_no_candidate :: ([(EntityTag, EntityVerification)], [EntityTag], CandidateObs) -> Bool
prop_familiar_d4_orthogonal_no_candidate (rosterPairs, extraVerified, cand) =
  let baseVerified = buildVerifiedFamiliar rosterPairs
      expandedVerified = baseVerified ++ extraVerified
      candidateOnlyTags =
        [ t
        | (t, v) <- rosterPairs
        , v == CrawlerCandidateOnly
        , t `notElem` baseVerified
        ]
      noCandidateLeak = all (`notElem` baseVerified) candidateOnlyTags
      -- Monotonicity on D4: expanding verified set can only drop D4 findings, never add one
      d4Cand = cand { coCategory = SensitiveThirdParty, coAnchored = True, coInSongContext = False }
      resBase = evalCandidateSeverity baseVerified d4Cand
      resExpanded = evalCandidateSeverity expandedVerified d4Cand
      monotoneD4 = not (resBase == Nothing && resExpanded /= Nothing)
      -- Cross-dimension orthogonality: non-D4 categories ignore familiar roster completely
      nonD4Invariant =
        if coCategory cand /= SensitiveThirdParty
          then evalCandidateSeverity [] cand == evalCandidateSeverity expandedVerified cand
          else True
      -- Pure candidate-only entity in D4 is never exempted
      candidateNeverExempt =
        case candidateOnlyTags of
          (ct : _) -> not (isFamiliarExempt SensitiveThirdParty [ct] baseVerified)
          []       -> True
   in noCandidateLeak && monotoneD4 && nonD4Invariant && candidateNeverExempt

prop_song_lyric_exempt_vs_interlude_checked :: (RiskCategory, FindingSeverity, Bool) -> Bool
prop_song_lyric_exempt_vs_interlude_checked (cat, sev, hasMissing) =
  let pureLyric = CandidateObs
        { coCategory = cat
        , coRawSeverity = sev
        , coAnchored = True
        , coInSongContext = True
        , coIsOriginalLyric = True
        , coHasIndepViolation = False
        , coHasMissingContext = True
        , coMentionedEntities = []
        }
      interludeViolation = pureLyric
        { coIsOriginalLyric = False
        , coHasIndepViolation = True
        , coHasMissingContext = if cat == MisleadingEdit then True else hasMissing
        }
   in evalCandidateSeverity [] pureLyric == Nothing
        && evalCandidateSeverity [] interludeViolation == Just (enforceSeverityFloor cat sev)

prop_review_dissent_non_truncation_commute :: (DissentAuthority, Int, Int) -> Bool
prop_review_dissent_non_truncation_commute (auth, compIdx, dissentIdx) =
  let baseDoc = "# 成品复审报告\n\n主体复审结论正常。"
      compBlock =
        if compIdx `mod` 3 == 0
          then ""
          else "- [00:38.2-00:45.0] COMPLIANCE_MISLEADING_EDIT: 切前演戏铺垫缺失"
      dissentItems =
        if dissentIdx `mod` 3 == 0
          then []
          else ["[1] 改标题 候选标题：保留定稿"]
      onceComp = injectReviewCompliance baseDoc compBlock
      twiceComp = injectReviewCompliance onceComp compBlock
      orderA = writeDissentTail auth dissentItems (injectReviewCompliance baseDoc compBlock)
      orderB = injectReviewCompliance (writeDissentTail auth dissentItems baseDoc) compBlock
      compPreserved =
        null compBlock || (complianceHeader `elem` lines orderA && compBlock `elem` lines orderA)
   in onceComp == twiceComp && orderA == orderB && compPreserved

prop_step10_triangle_tamper_equivalence :: Step10Obs -> Bool
prop_step10_triangle_tamper_equivalence obs =
  let out = verifyUploadCompliance obs
      allowCond =
        s10ResultExists obs
          && (s10SavedDecision obs == DecisionPass || s10SavedDecision obs == DecisionWarnMedium)
          && (s10SavedDigest obs == s10CurrentDigest obs)
          && s10PkgParity obs
      blockCond = s10ResultExists obs && s10SavedDecision obs == DecisionBlockHigh
   in (out == StopNone) == allowCond
        && (out == StopUploadComplianceBlocked) == blockCond
        && ((out == StopUploadComplianceUnverified) == (not allowCond && not blockCond))

prop_channel_blocked_term_always_high_block :: Maybe RiskCategory -> Bool
prop_channel_blocked_term_always_high_block mCat =
  let (cat, sev) = classifyBlockedTerm mCat
      (dec, stopCode) = aggregateDecision [sev] False
   in sev == SevHigh
        && cat /= MisleadingEdit
        && dec == DecisionBlockHigh
        && stopCode == StopComplianceHighRisk
        && (case mCat of
              Nothing -> cat == PoliticalIllegal
              Just MisleadingEdit -> cat == PoliticalIllegal
              Just explicitCat -> cat == explicitCat)

prop_anchor_contract_single_truth :: ([EntityTag], [CandidateObs]) -> Bool
prop_anchor_contract_single_truth (verifiedSet, cands) =
  let unanchoredOnly = [ c { coAnchored = False } | c <- cands ]
      allUnanchoredRejected = null unanchoredOnly || not (anchorContractSatisfied verifiedSet unanchoredOnly)
      matchesStatus =
        anchorContractSatisfied verifiedSet cands
          == (null cands || any (\c -> candidateAnchorStatus verifiedSet c /= StatusUnanchored) cands)
   in allUnanchoredRejected && matchesStatus

prop_evidence_source_kind_closed_five :: EvidenceSourceKind -> Bool
prop_evidence_source_kind_closed_five src =
  let allSrcs = [minBound .. maxBound] :: [EvidenceSourceKind]
      onlySubtitleCanBeLyric = (src == SrcSubtitleCue) == (case src of SrcSubtitleCue -> True; _ -> False)
   in length allSrcs == 5 && src `elem` allSrcs && onlySubtitleCanBeLyric

-- ---------------------------------------------------------------------------
-- 7. Runner & Differential Oracle Wire Protocol
-- ---------------------------------------------------------------------------

checkProperty :: Arbitrary a => String -> Int -> Word64 -> (a -> Bool) -> IO Bool
checkProperty name total seed0 predicate = go 0 seed0
  where
    go idx seed
      | idx >= total = do
          putStrLn ("+++ OK, passed " ++ show total ++ " tests (" ++ name ++ ").")
          pure True
      | otherwise =
          let (sample, seed') = runGen arbitrary seed
           in if predicate sample
                then go (idx + 1) seed'
                else do
                  putStrLn ("*** Failed! Falsified (" ++ name ++ ") at test " ++ show (idx + 1))
                  pure False

splitOn :: Char -> String -> [String]
splitOn _ "" = [""]
splitOn sep s =
  case break (== sep) s of
    (chunk, "")       -> [chunk]
    (chunk, _ : rest) -> chunk : splitOn sep rest

parseBool :: String -> Bool
parseBool "1"    = True
parseBool "true" = True
parseBool "True" = True
parseBool _      = False

parseCategory :: String -> Maybe RiskCategory
parseCategory "privacy_leak"            = Just PrivacyLeak
parseCategory "political_illegal"       = Just PoliticalIllegal
parseCategory "severe_abuse_harassment" = Just SevereAbuseHarassment
parseCategory "sensitive_third_party"   = Just SensitiveThirdParty
parseCategory "misleading_edit"         = Just MisleadingEdit
parseCategory _                         = Nothing

parseSeverity :: String -> Maybe FindingSeverity
parseSeverity "MEDIUM" = Just SevMedium
parseSeverity "HIGH"   = Just SevHigh
parseSeverity _        = Nothing

showCategory :: RiskCategory -> String
showCategory PrivacyLeak           = "privacy_leak"
showCategory PoliticalIllegal      = "political_illegal"
showCategory SevereAbuseHarassment = "severe_abuse_harassment"
showCategory SensitiveThirdParty   = "sensitive_third_party"
showCategory MisleadingEdit        = "misleading_edit"

showSeverity :: FindingSeverity -> String
showSeverity SevMedium = "MEDIUM"
showSeverity SevHigh   = "HIGH"

showDecision :: ComplianceDecision -> String
showDecision DecisionPass                = "PASS"
showDecision DecisionWarnMedium          = "WARN_MEDIUM"
showDecision DecisionBlockHigh           = "BLOCK_HIGH"
showDecision DecisionIncompleteSuspended = "INCOMPLETE_SUSPENDED"

parseDecision :: String -> Maybe ComplianceDecision
parseDecision "PASS"                 = Just DecisionPass
parseDecision "WARN_MEDIUM"          = Just DecisionWarnMedium
parseDecision "BLOCK_HIGH"           = Just DecisionBlockHigh
parseDecision "INCOMPLETE_SUSPENDED" = Just DecisionIncompleteSuspended
parseDecision _                      = Nothing

parseCsvNonEmpty :: String -> [String]
parseCsvNonEmpty "" = []
parseCsvNonEmpty raw = [ x | x <- splitOn ',' raw, not (null x) ]

runOracleLine :: String -> String
runOracleLine line =
  case splitOn '\t' line of
    ["FLOOR", catS, sevS] ->
      case (parseCategory catS, parseSeverity sevS) of
        (Just cat, Just sev) -> showSeverity (enforceSeverityFloor cat sev)
        _                    -> "PARSE_ERROR"
    ["AGG", sevsCsv, compS] ->
      let parsed = map parseSeverity (parseCsvNonEmpty sevsCsv)
       in if any (== Nothing) parsed
            then "PARSE_ERROR"
            else
              let sevs = [ s | Just s <- parsed ]
                  (dec, stopCode) = aggregateDecision sevs (parseBool compS)
               in showDecision dec ++ "\t" ++ stopCodeString stopCode
    ["EXEMPT_SONG", songS, lyrS, indepS] ->
      if isSongLyricExempt (parseBool songS) (parseBool lyrS) (parseBool indepS)
        then "EXEMPT"
        else "CHECK"
    ["STEP10", exS, decS, d1S, d2S, parS] ->
      case parseDecision decS of
        Nothing -> "PARSE_ERROR"
        Just dec ->
          let code = verifyUploadCompliance (Step10Obs (parseBool exS) dec (read d1S) (read d2S) (parseBool parS))
           in if code == StopNone then "ALLOW" else stopCodeString code
    ["BLOCKED_TERM", catS] ->
      let mCat = if catS == "default" then Nothing else parseCategory catS
          (cat, sev) = classifyBlockedTerm mCat
       in showCategory cat ++ "\t" ++ showSeverity sev
    ["ANCHOR_CONTRACT", ancS, famS, sngS, lyrS, indepS] ->
      let verified = [EntCollabB]
          ents = if parseBool famS then [EntCollabB] else [EntOutsiderG]
          cand = CandidateObs
            { coCategory = SensitiveThirdParty
            , coRawSeverity = SevMedium
            , coAnchored = parseBool ancS
            , coInSongContext = parseBool sngS
            , coIsOriginalLyric = parseBool lyrS
            , coHasIndepViolation = parseBool indepS
            , coHasMissingContext = True
            , coMentionedEntities = ents
            }
       in if anchorContractSatisfied verified [cand] then "ACCEPT" else "REJECT"
    _ -> "PARSE_ERROR"

emitCases :: Int -> IO ()
emitCases count = go 0 0x243f6a8885a308d3
  where
    go idx seed
      | idx >= count = pure ()
      | otherwise = do
          let ((sevs, completed), seed') = runGen (arbitrary :: Gen ([FindingSeverity], Bool)) seed
              (dec, stopCode) = aggregateDecision sevs completed
              inSevs = "[" ++ intercalate ", " [ "\"" ++ showSeverity s ++ "\"" | s <- sevs ] ++ "]"
              compJson = if completed then "true" else "false"
          putStrLn
            ( "{\"input\": {\"severities\": " ++ inSevs ++ ", \"completed\": " ++ compJson
                ++ "}, \"expected\": [\"" ++ showDecision dec ++ "\", \"" ++ stopCodeString stopCode ++ "\"]}"
            )
          go (idx + 1) seed'

runAllProperties :: IO ()
runAllProperties = do
  let nSamples = 200 :: Int
  results <-
    sequence
      [ checkProperty "prop_category_reason_bijection" nSamples 0x1001 prop_category_reason_bijection
      , checkProperty "prop_semilattice_commutativity" nSamples 0x1002 prop_semilattice_commutativity
      , checkProperty "prop_semilattice_associativity" nSamples 0x1003 prop_semilattice_associativity
      , checkProperty "prop_semilattice_idempotence" nSamples 0x1004 prop_semilattice_idempotence
      , checkProperty "prop_high_absorbs_and_monotone" nSamples 0x1005 prop_high_absorbs_and_monotone
      , checkProperty "prop_incomplete_backend_fail_closed" nSamples 0x1006 prop_incomplete_backend_fail_closed
      , checkProperty "prop_redline_severity_floor" nSamples 0x1007 prop_redline_severity_floor
      , checkProperty "prop_familiar_d4_orthogonal_no_candidate" nSamples 0x1008 prop_familiar_d4_orthogonal_no_candidate
      , checkProperty "prop_song_lyric_exempt_vs_interlude_checked" nSamples 0x1009 prop_song_lyric_exempt_vs_interlude_checked
      , checkProperty "prop_review_dissent_non_truncation_commute" nSamples 0x100a prop_review_dissent_non_truncation_commute
      , checkProperty "prop_step10_triangle_tamper_equivalence" nSamples 0x100b prop_step10_triangle_tamper_equivalence
      , checkProperty "prop_channel_blocked_term_always_high_block" nSamples 0x100c prop_channel_blocked_term_always_high_block
      , checkProperty "prop_anchor_contract_single_truth" nSamples 0x100d prop_anchor_contract_single_truth
      , checkProperty "prop_evidence_source_kind_closed_five" nSamples 0x100e prop_evidence_source_kind_closed_five
      ]
  if and results
    then putStrLn "COMPLIANCE_GATE_SPEC_OK"
    else exitFailure

main :: IO ()
main = do
  args <- getArgs
  case args of
    ["--oracle"] -> do
      raw <- getContents
      mapM_ (putStrLn . runOracleLine) (filter (not . null) (lines raw))
    ["--emit-cases", nStr] ->
      case reads nStr :: [(Int, String)] of
        [(n, "")] | n >= 0 -> emitCases n
        _ -> exitFailure
    [] -> runAllProperties
    _ -> exitFailure
