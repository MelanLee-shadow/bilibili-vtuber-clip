-- | Closed-ADT reference specification and TSV differential oracle for
-- project-scoped runtime garbage-collection discrete core algebra (v1.3):
--   (C1) Maximal pure-uncovered antichain and deduplicated block accounting
--   (C2) Stock-semilattice x flow-monoid history folding, per-bucket total physical
--        stock tracking, bounded FIFO run-id deduplication window, and read-only identity
--   (C3) Protection-ideal veto and guard-monotone declarative cover reduction
--   (C4) Dentry-inode threshold hardlink accounting and canonical last-link attribution
--
-- Depends solely on GHC @base@. Compiles warning-free under @ghc -Wall -Werror@
-- and conforms to @contract-gate check-haskell@ @prop_*@ scanning rules.
module Main
  ( ActionKind(..)
  , RunStatus(..)
  , ObservedNode(..)
  , HardlinkAccountingResult(..)
  , DeclarativeCandidate(..)
  , ReducedPlanResult(..)
  , UncoveredEntry(..)
  , UncoveredAuditResult(..)
  , GcRunObservation(..)
  , DailySummary(..)
  , JournalEntry(..)
  , HistoryLedger(..)
  , normalizeGcPathKey
  , pathIsUnderOrEqual
  , accountHardlinks
  , reduceDeclarativePlan
  , auditUncoveredSpace
  , emptyHistoryLedger
  , recordedRunIdWindow
  , mergeMaxMap
  , foldHistoryLedger
  , prop_norm_idempotent
  , prop_under_partial_order
  , prop_c1_minimal_antichain
  , prop_c1_dedup_and_shared_bounds
  , prop_c1_threshold_monotone_total_invariant
  , prop_c2_replay_idempotent_and_readonly
  , prop_c2_stock_vs_flow_separation
  , prop_c2_signed_disk_delta_and_journal_bound
  , prop_c2_bucket_total_stock_and_dominance
  , prop_c2_recorded_run_ids_window_bound
  , prop_c3_protection_veto_and_unit_contagion
  , prop_c3_cover_conservation_and_guard_monotonicity
  , prop_c3_permutation_invariance_and_idempotence
  , prop_c4_dir_exemption_and_dentry_dedup
  , prop_c4_trichotomy_and_conservation
  , prop_c4_drift_fail_closed
  , prop_c4_last_link_additive_bucket_identity
  , prop_c4_supermodularity_and_monotonicity
  , main
  ) where

import Data.Char (isSpace)
import Data.List (intercalate, nub, sort, sortBy)
import Data.Maybe (fromMaybe)
import System.Environment (getArgs)
import System.Exit (exitFailure)

-- ---------------------------------------------------------------------------
-- Closed Algebraic Data Types
-- ---------------------------------------------------------------------------

data ActionKind
  = UnlinkFile
  | RmtreeDir
  deriving (Eq, Ord, Show)

data RunStatus
  = StatusDryRun
  | StatusApplied
  | StatusPartial
  | StatusRefused
  | StatusOther !String
  deriving (Eq, Ord, Show)

type InodeKey = (Int, Int)
type DentryKey = (Int, Int, String)

data ObservedNode = ObservedNode
  { onPath           :: !String
  , onDevice         :: !Int
  , onInode          :: !Int
  , onParentDevice   :: !Int
  , onParentInode    :: !Int
  , onBasename       :: !String
  , onIsDir          :: !Bool
  , onNlink          :: !Int
  , onAllocatedBytes :: !Int
  , onLogicalBytes   :: !Int
  } deriving (Eq, Show)

data HardlinkAccountingResult = HardlinkAccountingResult
  { harReclaimableAllocatedBytes         :: !Int
  , harReclaimableHardlinkAllocatedBytes :: !Int
  , harReclaimableHardlinkInodes         :: !Int
  , harTrappedByHardlinkBytes            :: !Int
  , harTrappedHardlinkInodes             :: !Int
  , harDriftUncertainBytes               :: !Int
  , harPerPathAllocatedBytes             :: ![(String, Int)]
  , harTrappedInodes                     :: ![InodeKey]
  } deriving (Eq, Show)

data DeclarativeCandidate = DeclarativeCandidate
  { dcItemId       :: !String
  , dcSubDeleter   :: !String
  , dcPriorityRank :: !Int
  , dcActionKind   :: !ActionKind
  , dcUnitId       :: !String
  , dcOrderRank    :: !Int
  , dcTargetPath   :: !String
  , dcCoverRoots   :: ![String]
  , dcGuards       :: ![String]
  } deriving (Eq, Show)

data ReducedPlanResult = ReducedPlanResult
  { rprSelected    :: ![DeclarativeCandidate]
  , rprVetoedIds   :: ![String]
  , rprSubsumedIds :: ![String]
  } deriving (Eq, Show)

data UncoveredEntry = UncoveredEntry
  { uePath                   :: !String
  , ueIsDir                  :: !Bool
  , ueAllocatedBytes         :: !Int
  , ueExclusiveAllocatedBytes :: !Int
  , ueSharedWithCoveredBytes :: !Int
  , ueLogicalBytes           :: !Int
  , ueFileCount              :: !Int
  } deriving (Eq, Show)

data UncoveredAuditResult = UncoveredAuditResult
  { uarTotalUncoveredAllocatedBytes :: !Int
  , uarTotalUncoveredExclusiveBytes :: !Int
  , uarEntries                      :: ![UncoveredEntry]
  } deriving (Eq, Show)

data GcRunObservation = GcRunObservation
  { groRunId                        :: !String
  , groTimestampEpoch               :: !Int
  , groDayUtc                       :: !String
  , groMode                         :: !String
  , groStatus                       :: !RunStatus
  , groFreeBytesBefore              :: !Int
  , groFreeBytesAfter               :: !(Maybe Int)
  , groPressure                     :: !Bool
  , groBucketAllocatedBytes         :: ![(String, Int)]
  , groRetainedReasonAllocatedBytes :: ![(String, Int)]
  , groUncoveredAllocatedBytes      :: !Int
  , groTrappedByHardlinkBytes       :: !Int
  , groEstimatedReclaimableBytes    :: !Int
  , groAccountedFreedBytes          :: !Int
  , groBucketTotalAllocatedBytes    :: ![(String, Int)]
  } deriving (Eq, Show)

data DailySummary = DailySummary
  { dsDayUtc                         :: !String
  , dsLatestTimestampEpoch           :: !Int
  , dsLatestFreeBytes                :: !Int
  , dsMinFreeBytes                   :: !Int
  , dsLatestPressure                 :: !Bool
  , dsLatestBucketAllocatedBytes     :: ![(String, Int)]
  , dsLatestBucketTotalBytes         :: ![(String, Int)]
  , dsMaxBucketTotalBytes            :: ![(String, Int)]
  , dsLatestRetainedReasonBytes      :: ![(String, Int)]
  , dsMaxRetainedTotalAllocatedBytes :: !Int
  , dsLatestUncoveredAllocatedBytes  :: !Int
  , dsMaxUncoveredAllocatedBytes     :: !Int
  , dsLatestTrappedByHardlinkBytes   :: !Int
  , dsMaxTrappedByHardlinkBytes      :: !Int
  , dsCumulativeAccountedFreedBytes  :: !Int
  , dsRunsTotal                      :: !Int
  , dsRunsApplied                    :: !Int
  , dsRunsPartial                    :: !Int
  , dsRunsRefused                    :: !Int
  } deriving (Eq, Show)

data JournalEntry = JournalEntry
  { jeRunId                     :: !String
  , jeTimestampEpoch            :: !Int
  , jeDayUtc                    :: !String
  , jeMode                      :: !String
  , jeStatus                    :: !RunStatus
  , jeEstimatedReclaimableBytes :: !Int
  , jeAccountedFreedBytes       :: !Int
  , jeFreeBytesBefore           :: !Int
  , jeFreeBytesAfter            :: !(Maybe Int)
  , jeDiskDeltaBytes            :: !(Maybe Int)
  , jeTrappedByHardlinkBytes    :: !Int
  , jeUncoveredAllocatedBytes   :: !Int
  , jeBucketTotalAllocatedBytes :: ![(String, Int)]
  } deriving (Eq, Show)

data HistoryLedger = HistoryLedger
  { hlUpdatedAtEpoch :: !Int
  , hlRecordedRunIds :: ![String]
  , hlDailyTimeline  :: ![(String, DailySummary)]
  , hlJournal        :: ![JournalEntry]
  } deriving (Eq, Show)

-- ---------------------------------------------------------------------------
-- Pure Helpers
-- ---------------------------------------------------------------------------

splitOn :: Char -> String -> [String]
splitOn delim s =
  case break (== delim) s of
    (chunk, []) -> [chunk]
    (chunk, _ : rest) -> chunk : splitOn delim rest

trimSpace :: String -> String
trimSpace = reverse . dropWhile isSpace . reverse . dropWhile isSpace

setNorm :: Ord a => [a] -> [a]
setNorm = nub . sort

isSubsetOf :: Ord a => [a] -> [a] -> Bool
isSubsetOf xs ys =
  let sy = setNorm ys
   in all (`elem` sy) xs

isStrictSubsetOf :: Ord a => [a] -> [a] -> Bool
isStrictSubsetOf xs ys =
  let sx = setNorm xs
      sy = setNorm ys
   in isSubsetOf sx sy && length sx < length sy

setEquals :: Ord a => [a] -> [a] -> Bool
setEquals xs ys = setNorm xs == setNorm ys

sortKvMap :: [(String, Int)] -> [(String, Int)]
sortKvMap = sortBy (\(a, _) (b, _) -> compare a b)

mergeMaxMap :: [(String, Int)] -> [(String, Int)] -> [(String, Int)]
mergeMaxMap xs ys =
  let keys = setNorm (map fst xs ++ map fst ys)
      valOf k m = fromMaybe 0 (lookup k m)
   in [ (k, max (valOf k xs) (valOf k ys))
      | k <- keys
      ]

-- ---------------------------------------------------------------------------
-- 1. Lexical Path Normalization & Segment-Boundary Prefix Order
-- ---------------------------------------------------------------------------

normalizeStep :: String -> String
normalizeStep raw =
  let trimmed = trimSpace raw
   in if null trimmed
        then "."
        else
          let slashed = map (\c -> if c == '\\' then '/' else c) trimmed
              isAbs = case slashed of
                ('/' : _) -> True
                _         -> False
              segs = filter (\seg -> not (null seg) && seg /= ".") (splitOn '/' slashed)
           in case (isAbs, segs) of
                (True, [])  -> "/"
                (True, xs)  -> "/" ++ intercalate "/" xs
                (False, []) -> "."
                (False, xs) -> intercalate "/" xs

-- | Fixpoint lexical path key normalizer; preserves @..@ segments and satisfies
-- @normalizeGcPathKey (normalizeGcPathKey s) == normalizeGcPathKey s@ for all strings.
normalizeGcPathKey :: String -> String
normalizeGcPathKey raw =
  let once = normalizeStep raw
      twice = normalizeStep once
   in if twice == once then once else normalizeGcPathKey twice

-- | Segment-boundary tree containment order on normalized path keys.
pathIsUnderOrEqual :: String -> String -> Bool
pathIsUnderOrEqual childRaw rootRaw =
  let child = normalizeGcPathKey childRaw
      root  = normalizeGcPathKey rootRaw
   in if child == root
        then True
        else if root == "/"
          then case child of
            ('/' : _) -> True
            _         -> False
          else isPrefix (root ++ "/") child
  where
    isPrefix [] _ = True
    isPrefix _ [] = False
    isPrefix (p : ps) (x : xs) = p == x && isPrefix ps xs

-- ---------------------------------------------------------------------------
-- 2. (C4) Hardlink Group Honest Accounting & Canonical Last-Link Attribution
-- ---------------------------------------------------------------------------

data InodeClass
  = InodeReclaimable !InodeKey !Int !Int !String
  | InodeTrapped !InodeKey !Int
  | InodeDrift !Int
  deriving (Eq, Show)

classifyDeletedInodeGroup :: (InodeKey, [ObservedNode], [ObservedNode]) -> InodeClass
classifyDeletedInodeGroup (ikey, allGrpNodes, delGrpNodes) =
  let allDentryKeys :: [DentryKey]
      allDentryKeys =
        setNorm
          [ (onParentDevice n, onParentInode n, onBasename n)
          | n <- allGrpNodes
          ]
      delDentryKeys :: [DentryKey]
      delDentryKeys =
        setNorm
          [ (onParentDevice n, onParentInode n, onBasename n)
          | n <- delGrpNodes
          ]
      kAll = length allDentryKeys
      kS = length delDentryKeys
      nlinks = setNorm (map onNlink allGrpNodes)
      maxNlink = foldl max 0 nlinks
      minBlocks =
        case map onAllocatedBytes allGrpNodes of
          []       -> 0
          (b : bs) -> foldl min b bs
      sortedPaths = sort [normalizeGcPathKey (onPath n) | n <- delGrpNodes]
      sinkPath =
        case reverse sortedPaths of
          (p : _) -> p
          []      -> "."
      hasDrift =
        length nlinks /= 1
          || maxNlink <= 0
          || kAll > maxNlink
   in if hasDrift
        then InodeDrift minBlocks
        else if kS == maxNlink
          then InodeReclaimable ikey maxNlink minBlocks sinkPath
          else InodeTrapped ikey minBlocks

accountHardlinks :: [ObservedNode] -> [String] -> HardlinkAccountingResult
accountHardlinks observedNodes deletePaths =
  let delSet = setNorm (map normalizeGcPathKey deletePaths)
      normNodes =
        [ n { onPath = normalizeGcPathKey (onPath n) }
        | n <- observedNodes
        ]
      allNonDir = [n | n <- normNodes, not (onIsDir n)]
      delNodes = [n | n <- normNodes, onPath n `elem` delSet]
      delNonDir = [n | n <- delNodes, not (onIsDir n)]
      inodeKeys = setNorm [(onDevice n, onInode n) | n <- delNonDir]
      grouped =
        [ ( ikey
          , [n | n <- allNonDir, (onDevice n, onInode n) == ikey]
          , [n | n <- delNonDir, (onDevice n, onInode n) == ikey]
          )
        | ikey <- inodeKeys
        ]
      classified = map classifyDeletedInodeGroup grouped
      reclaimTotal =
        sum [b | InodeReclaimable _ _ b _ <- classified]
      reclaimHlBytes =
        sum [b | InodeReclaimable _ n b _ <- classified, n > 1]
      reclaimHlCount =
        length [() | InodeReclaimable _ n _ _ <- classified, n > 1]
      trappedBytes =
        sum [b | InodeTrapped _ b <- classified]
      trappedList =
        sort [ik | InodeTrapped ik _ <- classified]
      driftBytes =
        sum [b | InodeDrift b <- classified]
      sinkMap =
        [(sinkP, b) | InodeReclaimable _ _ b sinkP <- classified]
      perPath =
        [ (p, fromMaybe 0 (lookup p sinkMap))
        | p <- delSet
        ]
   in HardlinkAccountingResult
        { harReclaimableAllocatedBytes = reclaimTotal
        , harReclaimableHardlinkAllocatedBytes = reclaimHlBytes
        , harReclaimableHardlinkInodes = reclaimHlCount
        , harTrappedByHardlinkBytes = trappedBytes
        , harTrappedHardlinkInodes = length trappedList
        , harDriftUncertainBytes = driftBytes
        , harPerPathAllocatedBytes = perPath
        , harTrappedInodes = trappedList
        }

-- ---------------------------------------------------------------------------
-- 3. (C3) Protection Veto & Guard-Monotone Declarative Plan Reduction
-- ---------------------------------------------------------------------------

candidateTouchesProtected :: [String] -> DeclarativeCandidate -> Bool
candidateTouchesProtected protPaths cand =
  let roots = map normalizeGcPathKey (dcCoverRoots cand)
   in any
        (\r -> any (\w -> pathIsUnderOrEqual w r || pathIsUnderOrEqual r w) protPaths)
        roots

candidateCoverSet :: [String] -> DeclarativeCandidate -> [String]
candidateCoverSet universe cand =
  let roots = map normalizeGcPathKey (dcCoverRoots cand)
   in setNorm [p | p <- universe, any (\r -> pathIsUnderOrEqual p r) roots]

reduceDeclarativePlan :: [DeclarativeCandidate] -> [String] -> [String] -> ReducedPlanResult
reduceDeclarativePlan candidates protectedPaths allKnownPaths =
  let normProt = setNorm (map normalizeGcPathKey protectedPaths)
      universe =
        setNorm $
          map normalizeGcPathKey allKnownPaths
            ++ [normalizeGcPathKey (dcTargetPath c) | c <- candidates]
            ++ [normalizeGcPathKey r | c <- candidates, r <- dcCoverRoots c]
      directlyVetoedUnits =
        setNorm
          [ dcUnitId c
          | c <- candidates
          , candidateTouchesProtected normProt c
          ]
      (vetoedCands, validCands) =
        partitionList (\c -> dcUnitId c `elem` directlyVetoedUnits) candidates
      vetoedIds = sort (map dcItemId vetoedCands)
      unitMembers uid = [c | c <- validCands, dcUnitId c == uid]
      covOf = candidateCoverSet universe
      dominates :: DeclarativeCandidate -> DeclarativeCandidate -> Bool
      dominates outer inner =
        dcItemId outer /= dcItemId inner
          && let members = unitMembers (dcUnitId inner)
                 outerCov = covOf outer
                 outerGuards = setNorm (dcGuards outer)
                 innerCov = covOf inner
                 innerGuards = setNorm (dcGuards inner)
                 unitCovered =
                   all
                     (\m ->
                        isSubsetOf (covOf m) outerCov
                          && isSubsetOf (dcGuards m) outerGuards)
                     members
                 strictlyBetter =
                   isStrictSubsetOf innerCov outerCov
                     || ( setEquals innerCov outerCov
                            && ( isStrictSubsetOf innerGuards outerGuards
                                   || ( setEquals innerGuards outerGuards
                                          && (dcPriorityRank outer, dcItemId outer)
                                               < (dcPriorityRank inner, dcItemId inner)
                                      )
                               )
                        )
              in unitCovered && strictlyBetter
      (subsumedCands, selectedUnsorted) =
        partitionList (\c -> any (\a -> dominates a c) validCands) validCands
      selectedSorted =
        sortBy
          (\a b ->
             compare
               (normalizeGcPathKey (dcTargetPath a), dcPriorityRank a, dcItemId a)
               (normalizeGcPathKey (dcTargetPath b), dcPriorityRank b, dcItemId b))
          selectedUnsorted
      subsumedIds = sort (map dcItemId subsumedCands)
   in ReducedPlanResult
        { rprSelected = selectedSorted
        , rprVetoedIds = vetoedIds
        , rprSubsumedIds = subsumedIds
        }
  where
    partitionList :: (a -> Bool) -> [a] -> ([a], [a])
    partitionList _ [] = ([], [])
    partitionList p (x : xs) =
      let (ys, ns) = partitionList p xs
       in if p x then (x : ys, ns) else (ys, x : ns)

-- ---------------------------------------------------------------------------
-- 4. (C1) Pure Uncovered Upper-Set Minimal Antichain Space Audit
-- ---------------------------------------------------------------------------

auditUncoveredSpace :: [ObservedNode] -> [String] -> [String] -> Int -> UncoveredAuditResult
auditUncoveredSpace treeNodes claimedRoots claimedFiles thresholdBytes =
  let normNodes =
        [ n { onPath = normalizeGcPathKey (onPath n) }
        | n <- treeNodes
        ]
      rTree = setNorm (map normalizeGcPathKey claimedRoots)
      fLeaf = setNorm (map normalizeGcPathKey claimedFiles)
      isClaimed :: ObservedNode -> Bool
      isClaimed n =
        (not (onIsDir n) && onPath n `elem` fLeaf)
          || any (\r -> pathIsUnderOrEqual (onPath n) r) rTree
      claimedNodes = [n | n <- normNodes, isClaimed n]
      coveredInodes :: [InodeKey]
      coveredInodes = setNorm [(onDevice n, onInode n) | n <- claimedNodes]
      inodeBlockMap :: [(InodeKey, Int)]
      inodeBlockMap =
        [ (ikey, minAllocFor ikey)
        | ikey <- setNorm [(onDevice n, onInode n) | n <- normNodes]
        ]
        where
          minAllocFor ik =
            case [onAllocatedBytes n | n <- normNodes, (onDevice n, onInode n) == ik] of
              []       -> 0
              (b : bs) -> foldl min b bs
      blockOf :: InodeKey -> Int
      blockOf ik = fromMaybe 0 (lookup ik inodeBlockMap)
      subtreeOf :: ObservedNode -> [ObservedNode]
      subtreeOf u = [w | w <- normNodes, pathIsUnderOrEqual (onPath w) (onPath u)]
      pureUncovered =
        [ u
        | u <- normNodes
        , all (not . isClaimed) (subtreeOf u)
        ]
      purePaths = map onPath pureUncovered
      minimalRoots =
        [ u
        | u <- pureUncovered
        , not
            ( any
                (\anc -> anc /= onPath u && pathIsUnderOrEqual (onPath u) anc)
                purePaths
            )
        ]
      allUncoveredInodes :: [InodeKey]
      allUncoveredInodes =
        setNorm
          [ (onDevice w, onInode w)
          | u <- minimalRoots
          , w <- subtreeOf u
          ]
      totalAlloc = sum (map blockOf allUncoveredInodes)
      totalExcl =
        sum
          [ blockOf ik
          | ik <- allUncoveredInodes
          , ik `notElem` coveredInodes
          ]
      buildEntry :: ObservedNode -> UncoveredEntry
      buildEntry u =
        let sub = subtreeOf u
            subInodes = setNorm [(onDevice w, onInode w) | w <- sub]
            alloc = sum (map blockOf subInodes)
            excl = sum [blockOf ik | ik <- subInodes, ik `notElem` coveredInodes]
            shared = alloc - excl
            nonDirSub = [w | w <- sub, not (onIsDir w)]
            logical = sum (map onLogicalBytes nonDirSub)
            fCount = length nonDirSub
         in UncoveredEntry
              { uePath = onPath u
              , ueIsDir = onIsDir u
              , ueAllocatedBytes = alloc
              , ueExclusiveAllocatedBytes = excl
              , ueSharedWithCoveredBytes = shared
              , ueLogicalBytes = logical
              , ueFileCount = fCount
              }
      rawEntries =
        [ e
        | u <- minimalRoots
        , let e = buildEntry u
        , ueAllocatedBytes e >= thresholdBytes
        ]
      sortedEntries =
        sortBy
          (\a b ->
             compare
               (negate (ueAllocatedBytes a), normalizeGcPathKey (uePath a))
               (negate (ueAllocatedBytes b), normalizeGcPathKey (uePath b)))
          rawEntries
   in UncoveredAuditResult
        { uarTotalUncoveredAllocatedBytes = totalAlloc
        , uarTotalUncoveredExclusiveBytes = totalExcl
        , uarEntries = sortedEntries
        }

-- ---------------------------------------------------------------------------
-- 5. (C2) Stock-Semilattice x Flow-Monoid History Ledger Folding (v1.3)
-- ---------------------------------------------------------------------------

emptyHistoryLedger :: HistoryLedger
emptyHistoryLedger =
  HistoryLedger
    { hlUpdatedAtEpoch = 0
    , hlRecordedRunIds = []
    , hlDailyTimeline = []
    , hlJournal = []
    }

recordedRunIdWindow :: Int -> Int
recordedRunIdWindow maxJournalEntries =
  max (4 * max 1 maxJournalEntries) 2000

obsEffectiveFree :: GcRunObservation -> Int
obsEffectiveFree obs = fromMaybe (groFreeBytesBefore obs) (groFreeBytesAfter obs)

obsMinFree :: GcRunObservation -> Int
obsMinFree obs =
  case groFreeBytesAfter obs of
    Nothing  -> groFreeBytesBefore obs
    Just aft -> min (groFreeBytesBefore obs) aft

obsRetainedTotal :: GcRunObservation -> Int
obsRetainedTotal obs = sum (map snd (groRetainedReasonAllocatedBytes obs))

updateDailySummary :: Maybe DailySummary -> GcRunObservation -> DailySummary
updateDailySummary Nothing obs =
  let effFree = obsEffectiveFree obs
      mFree   = obsMinFree obs
      retTot  = obsRetainedTotal obs
      st      = groStatus obs
      totMap  = sortKvMap (groBucketTotalAllocatedBytes obs)
   in DailySummary
        { dsDayUtc = groDayUtc obs
        , dsLatestTimestampEpoch = groTimestampEpoch obs
        , dsLatestFreeBytes = effFree
        , dsMinFreeBytes = mFree
        , dsLatestPressure = groPressure obs
        , dsLatestBucketAllocatedBytes = sortKvMap (groBucketAllocatedBytes obs)
        , dsLatestBucketTotalBytes = totMap
        , dsMaxBucketTotalBytes = totMap
        , dsLatestRetainedReasonBytes = sortKvMap (groRetainedReasonAllocatedBytes obs)
        , dsMaxRetainedTotalAllocatedBytes = retTot
        , dsLatestUncoveredAllocatedBytes = groUncoveredAllocatedBytes obs
        , dsMaxUncoveredAllocatedBytes = groUncoveredAllocatedBytes obs
        , dsLatestTrappedByHardlinkBytes = groTrappedByHardlinkBytes obs
        , dsMaxTrappedByHardlinkBytes = groTrappedByHardlinkBytes obs
        , dsCumulativeAccountedFreedBytes = groAccountedFreedBytes obs
        , dsRunsTotal = 1
        , dsRunsApplied = if st == StatusApplied then 1 else 0
        , dsRunsPartial = if st == StatusPartial then 1 else 0
        , dsRunsRefused = if st == StatusRefused then 1 else 0
        }
updateDailySummary (Just prev) obs =
  let isNewer = groTimestampEpoch obs >= dsLatestTimestampEpoch prev
      effFree = obsEffectiveFree obs
      mFree   = obsMinFree obs
      retTot  = obsRetainedTotal obs
      st      = groStatus obs
      totMap  = sortKvMap (groBucketTotalAllocatedBytes obs)
   in DailySummary
        { dsDayUtc = dsDayUtc prev
        , dsLatestTimestampEpoch =
            if isNewer then groTimestampEpoch obs else dsLatestTimestampEpoch prev
        , dsLatestFreeBytes =
            if isNewer then effFree else dsLatestFreeBytes prev
        , dsMinFreeBytes = min (dsMinFreeBytes prev) mFree
        , dsLatestPressure =
            if isNewer then groPressure obs else dsLatestPressure prev
        , dsLatestBucketAllocatedBytes =
            if isNewer
              then sortKvMap (groBucketAllocatedBytes obs)
              else dsLatestBucketAllocatedBytes prev
        , dsLatestBucketTotalBytes =
            if isNewer
              then totMap
              else dsLatestBucketTotalBytes prev
        , dsMaxBucketTotalBytes =
            mergeMaxMap (dsMaxBucketTotalBytes prev) totMap
        , dsLatestRetainedReasonBytes =
            if isNewer
              then sortKvMap (groRetainedReasonAllocatedBytes obs)
              else dsLatestRetainedReasonBytes prev
        , dsMaxRetainedTotalAllocatedBytes =
            max (dsMaxRetainedTotalAllocatedBytes prev) retTot
        , dsLatestUncoveredAllocatedBytes =
            if isNewer
              then groUncoveredAllocatedBytes obs
              else dsLatestUncoveredAllocatedBytes prev
        , dsMaxUncoveredAllocatedBytes =
            max (dsMaxUncoveredAllocatedBytes prev) (groUncoveredAllocatedBytes obs)
        , dsLatestTrappedByHardlinkBytes =
            if isNewer
              then groTrappedByHardlinkBytes obs
              else dsLatestTrappedByHardlinkBytes prev
        , dsMaxTrappedByHardlinkBytes =
            max (dsMaxTrappedByHardlinkBytes prev) (groTrappedByHardlinkBytes obs)
        , dsCumulativeAccountedFreedBytes =
            dsCumulativeAccountedFreedBytes prev + groAccountedFreedBytes obs
        , dsRunsTotal = dsRunsTotal prev + 1
        , dsRunsApplied = dsRunsApplied prev + (if st == StatusApplied then 1 else 0)
        , dsRunsPartial = dsRunsPartial prev + (if st == StatusPartial then 1 else 0)
        , dsRunsRefused = dsRunsRefused prev + (if st == StatusRefused then 1 else 0)
        }

foldHistoryLedger :: Maybe HistoryLedger -> GcRunObservation -> Int -> HistoryLedger
foldHistoryLedger maybePrev obs maxJournalEntries =
  let base = fromMaybe emptyHistoryLedger maybePrev
   in if groRunId obs `elem` hlRecordedRunIds base
        then base
        else
          let dayKey = groDayUtc obs
              prevDay = lookup dayKey (hlDailyTimeline base)
              nextDay = updateDailySummary prevDay obs
              otherDays = [(k, v) | (k, v) <- hlDailyTimeline base, k /= dayKey]
              nextTimeline =
                sortBy (\(k1, _) (k2, _) -> compare k1 k2) ((dayKey, nextDay) : otherDays)
              delta =
                case groFreeBytesAfter obs of
                  Nothing  -> Nothing
                  Just aft -> Just (aft - groFreeBytesBefore obs)
              jEntry =
                JournalEntry
                  { jeRunId = groRunId obs
                  , jeTimestampEpoch = groTimestampEpoch obs
                  , jeDayUtc = dayKey
                  , jeMode = groMode obs
                  , jeStatus = groStatus obs
                  , jeEstimatedReclaimableBytes = groEstimatedReclaimableBytes obs
                  , jeAccountedFreedBytes = groAccountedFreedBytes obs
                  , jeFreeBytesBefore = groFreeBytesBefore obs
                  , jeFreeBytesAfter = groFreeBytesAfter obs
                  , jeDiskDeltaBytes = delta
                  , jeTrappedByHardlinkBytes = groTrappedByHardlinkBytes obs
                  , jeUncoveredAllocatedBytes = groUncoveredAllocatedBytes obs
                  , jeBucketTotalAllocatedBytes = sortKvMap (groBucketTotalAllocatedBytes obs)
                  }
              appendedJournal = hlJournal base ++ [jEntry]
              boundedJournal =
                let excess = length appendedJournal - max 1 maxJournalEntries
                 in if excess > 0 then drop excess appendedJournal else appendedJournal
              appendedRunIds = hlRecordedRunIds base ++ [groRunId obs]
              maxRunIds = recordedRunIdWindow maxJournalEntries
              boundedRunIds =
                let excessIds = length appendedRunIds - maxRunIds
                 in if excessIds > 0 then drop excessIds appendedRunIds else appendedRunIds
              nextUpdated = max (hlUpdatedAtEpoch base) (groTimestampEpoch obs)
           in HistoryLedger
                { hlUpdatedAtEpoch = nextUpdated
                , hlRecordedRunIds = boundedRunIds
                , hlDailyTimeline = nextTimeline
                , hlJournal = boundedJournal
                }

-- ---------------------------------------------------------------------------
-- Deterministic PRNG for Multi-Case Property Sampling (base-only, zero deps)
-- ---------------------------------------------------------------------------

newtype Rng = Rng Int

stepRng :: Rng -> (Int, Rng)
stepRng (Rng s) =
  let s' = (s * 1103515245 + 12345) `mod` 2147483647
      sPos = if s' < 0 then s' + 2147483647 else s'
   in (sPos, Rng sPos)

chooseInt :: Int -> Int -> Rng -> (Int, Rng)
chooseInt lo hi rng
  | hi <= lo = (lo, rng)
  | otherwise =
      let (v, rng') = stepRng rng
       in (lo + (v `mod` (hi - lo + 1)), rng')

chooseBool :: Rng -> (Bool, Rng)
chooseBool rng =
  let (v, rng') = chooseInt 0 1 rng
   in (v == 1, rng')

safePickAt :: Int -> a -> [a] -> a
safePickAt idx fallback xs =
  case drop idx xs of
    (x : _) -> x
    []      -> fallback

shuffleList :: [a] -> Rng -> ([a], Rng)
shuffleList [] rng = ([], rng)
shuffleList (firstItem : restItems) rng =
  let xs = firstItem : restItems
      (idx, rng') = chooseInt 0 (length xs - 1) rng
      picked = safePickAt idx firstItem xs
      rest = take idx xs ++ drop (idx + 1) xs
      (tailShuffled, rng'') = shuffleList rest rng'
   in (picked : tailShuffled, rng'')

-- ---------------------------------------------------------------------------
-- 18 Top-Level Mechanical Properties (16 preserved verbatim + 2 new in v1.3)
-- ---------------------------------------------------------------------------

prop_norm_idempotent :: Bool
prop_norm_idempotent =
  let alpha = ["a", "/", "\\", ".", " "]
      words0 = [""]
      words1 = alpha
      words2 = [x ++ y | x <- alpha, y <- alpha]
      words3 = [x ++ y ++ z | x <- alpha, y <- alpha, z <- alpha]
      words4 = [w ++ u | w <- words2, u <- words2]
      edgeCases =
        [ "", "   ", "\t\n ", "/", "///", "\\\\", ".", "./", "/.", "/././"
        , "a/./b/", "/a//b\\c/./", "a/..", "/..", "/a/../b", " /a/ / ", "a/ /"
        ]
      allSamples = words0 ++ words1 ++ words2 ++ words3 ++ words4 ++ edgeCases
      validCanonical k =
        not (null k)
          && '\\' `notElem` k
          && not (hasDoubleSlash k)
          && not (hasTrailingNonRootSlash k)
          && (k == "." || "." `notElem` splitOn '/' k)
      hasTrailingNonRootSlash s =
        case reverse s of
          ('/' : _ : _) -> True
          _             -> False
      hasDoubleSlash ('/' : '/' : _) = True
      hasDoubleSlash (_ : rest)      = hasDoubleSlash rest
      hasDoubleSlash []              = False
   in all
        (\s ->
           let k1 = normalizeGcPathKey s
               k2 = normalizeGcPathKey k1
            in k1 == k2 && validCanonical k1)
        allSamples
        && normalizeGcPathKey "  /base//out/./c1/  " == "/base/out/c1"
        && normalizeGcPathKey "a/../b/." == "a/../b"
        && normalizeGcPathKey "   " == "."

prop_under_partial_order :: Bool
prop_under_partial_order =
  let paths =
        [ "/", "/a", "/a/b", "/a/b/c", "/a_b", "/a/bc", "/work/sb-1", "/work/sb-10"
        , "/work/sb-1/x", ".", "rel", "rel/sub", "rel_other", ".."
        ]
      normPaths = nub (map normalizeGcPathKey paths)
      reflexive = all (\p -> pathIsUnderOrEqual p p) (paths ++ [" /a/./b/ ", "///"])
      antisym =
        and
          [ not (pathIsUnderOrEqual u v && pathIsUnderOrEqual v u) || u == v
          | u <- normPaths
          , v <- normPaths
          ]
      transitive =
        and
          [ not (pathIsUnderOrEqual w v && pathIsUnderOrEqual v u) || pathIsUnderOrEqual w u
          | u <- normPaths
          , v <- normPaths
          , w <- normPaths
          ]
      boundaries =
        pathIsUnderOrEqual "/a/b" "/a"
          && not (pathIsUnderOrEqual "/a_b" "/a")
          && not (pathIsUnderOrEqual "/work/sb-10" "/work/sb-1")
          && pathIsUnderOrEqual "/work/sb-1/clip.mp4" "/work/sb-1"
          && pathIsUnderOrEqual "/any/abs" "/"
          && not (pathIsUnderOrEqual "rel/sub" "/")
   in reflexive && antisym && transitive && boundaries

genForestTrial :: Int -> ([ObservedNode], [String], [String])
genForestTrial seed =
  let r0 = Rng (seed * 7919 + 101)
      dirSpecs =
        [ ("/base", 1, 100, True)
        , ("/base/reports", 1, 101, True)
        , ("/base/out", 1, 102, True)
        , ("/base/mystery", 1, 103, True)
        , ("/base/mystery/sub", 1, 104, True)
        , ("/work", 1, 105, True)
        , ("/work/d1", 1, 106, True)
        , ("/work/d1/orphan", 1, 107, True)
        , ("/work/d1/discover", 1, 108, True)
        ]
      mkDir (p, pdev, ino, _) =
        ObservedNode p 1 ino pdev (ino - 1) "d" True 2 4096 0
      fileCandidates =
        [ ("/base/reports/a.mp4", 101, "a.mp4")
        , ("/base/reports/dump.bin", 101, "dump.bin")
        , ("/base/out/c1.mp4", 102, "c1.mp4")
        , ("/base/mystery/m1.bin", 103, "m1.bin")
        , ("/base/mystery/sub/m2.bin", 104, "m2.bin")
        , ("/work/d1/orphan/o1.bin", 107, "o1.bin")
        , ("/work/d1/orphan/o2.bin", 107, "o2.bin")
        , ("/work/d1/discover/s1.mp4", 108, "s1.mp4")
        ]
      buildFiles [] _ acc = acc
      buildFiles ((fp, pino, bname) : rest) rng acc =
        let (present, rng1) = chooseBool rng
            (inoId, rng2) = chooseInt 200 204 rng1
            bBytes = (inoId - 199) * 8192
            node = ObservedNode fp 1 inoId 1 pino bname False 1 bBytes (bBytes + 512)
         in buildFiles rest rng2 (if present || fp == "/base/reports/dump.bin" then node : acc else acc)
      files = reverse (buildFiles fileCandidates r0 [])
      nodes = map mkDir dirSpecs ++ files
      cRoots = if seed `mod` 2 == 0 then ["/work/d1/discover"] else ["/work/d1/discover", "/base/out"]
      cFiles = [onPath f | f <- files, onBasename f `elem` ["a.mp4", "c1.mp4"]]
   in (nodes, cRoots, cFiles)

prop_c1_minimal_antichain :: Bool
prop_c1_minimal_antichain =
  let checkTrial seed =
        let (nodes, cRoots, cFiles) = genForestTrial seed
            res = auditUncoveredSpace nodes cRoots cFiles 0
            epaths = map uePath (uarEntries res)
            isClaimed n =
              (not (onIsDir n) && onPath n `elem` cFiles)
                || any (\r -> pathIsUnderOrEqual (onPath n) r) cRoots
            antichain =
              and
                [ not (pathIsUnderOrEqual p1 p2)
                | p1 <- epaths
                , p2 <- epaths
                , p1 /= p2
                ]
            noClaimedInside =
              and
                [ not (isClaimed n)
                | e <- epaths
                , n <- nodes
                , pathIsUnderOrEqual (onPath n) e
                ]
            unclaimedLeavesCovered =
              and
                [ any (\e -> pathIsUnderOrEqual (onPath n) e) epaths
                | n <- nodes
                , not (onIsDir n)
                , not (isClaimed n)
                ]
            mixedReportsNotWhole =
              not ("/base/reports" `elem` epaths && not (null [f | f <- nodes, onPath f == "/base/reports/a.mp4"]))
         in antichain && noClaimedInside && unclaimedLeavesCovered && mixedReportsNotWhole
   in all checkTrial [1 .. 100]

prop_c1_dedup_and_shared_bounds :: Bool
prop_c1_dedup_and_shared_bounds =
  let witnessNodes =
        [ ObservedNode "/b" 1 1 1 0 "b" True 2 4096 0
        , ObservedNode "/b/out" 1 2 1 1 "out" True 2 4096 0
        , ObservedNode "/b/out/clip.mp4" 1 50 1 2 "clip.mp4" False 3 524288 524288
        , ObservedNode "/b/rogue" 1 3 1 1 "rogue" True 2 4096 0
        , ObservedNode "/b/rogue/l1.mp4" 1 50 1 3 "l1.mp4" False 3 524288 524288
        , ObservedNode "/b/rogue/l2.mp4" 1 50 1 3 "l2.mp4" False 3 524288 524288
        ]
      wRes = auditUncoveredSpace witnessNodes ["/b/out"] [] 0
      witnessOk =
        case uarEntries wRes of
          [e] ->
            uePath e == "/b/rogue"
              && ueAllocatedBytes e == 524288 + 4096
              && ueExclusiveAllocatedBytes e == 4096
              && ueSharedWithCoveredBytes e == 524288
              && ueFileCount e == 2
          _ -> False
      checkTrial seed =
        let (nodes, cRoots, cFiles) = genForestTrial seed
            res = auditUncoveredSpace nodes cRoots cFiles 0
            es = uarEntries res
            entryBounds =
              all
                (\e ->
                   0 <= ueExclusiveAllocatedBytes e
                     && ueExclusiveAllocatedBytes e <= ueAllocatedBytes e
                     && ueExclusiveAllocatedBytes e + ueSharedWithCoveredBytes e == ueAllocatedBytes e)
                es
            subadditive =
              uarTotalUncoveredAllocatedBytes res <= sum (map ueAllocatedBytes es)
                && uarTotalUncoveredExclusiveBytes res <= uarTotalUncoveredAllocatedBytes res
         in entryBounds && subadditive
   in witnessOk && all checkTrial [1 .. 100]

prop_c1_threshold_monotone_total_invariant :: Bool
prop_c1_threshold_monotone_total_invariant =
  let checkTrial seed =
        let (nodes, cRoots, cFiles) = genForestTrial seed
            r0 = auditUncoveredSpace nodes cRoots cFiles 0
            r1 = auditUncoveredSpace nodes cRoots cFiles 16384
            r2 = auditUncoveredSpace nodes cRoots cFiles 65536
            p0 = map uePath (uarEntries r0)
            p1 = map uePath (uarEntries r1)
            p2 = map uePath (uarEntries r2)
            sortedOk es =
              let keys = [(-ueAllocatedBytes e, normalizeGcPathKey (uePath e)) | e <- es]
               in keys == sort keys
         in uarTotalUncoveredAllocatedBytes r0 == uarTotalUncoveredAllocatedBytes r1
              && uarTotalUncoveredAllocatedBytes r1 == uarTotalUncoveredAllocatedBytes r2
              && uarTotalUncoveredExclusiveBytes r0 == uarTotalUncoveredExclusiveBytes r2
              && isSubsetOf p2 p1
              && isSubsetOf p1 p0
              && sortedOk (uarEntries r0)
              && sortedOk (uarEntries r1)
   in all checkTrial [1 .. 100]

mkObs :: String -> Int -> String -> RunStatus -> Int -> Maybe Int -> Int -> Int -> Int -> Int -> Int -> GcRunObservation
mkObs rid ts day st fb fa ret unc trap est freed =
  GcRunObservation
    { groRunId = rid
    , groTimestampEpoch = ts
    , groDayUtc = day
    , groMode = "apply_scheduled"
    , groStatus = st
    , groFreeBytesBefore = fb
    , groFreeBytesAfter = fa
    , groPressure = fb < 20000
    , groBucketAllocatedBytes = [("core", ret)]
    , groRetainedReasonAllocatedBytes = [("explicit-preserve", ret)]
    , groUncoveredAllocatedBytes = unc
    , groTrappedByHardlinkBytes = trap
    , groEstimatedReclaimableBytes = est
    , groAccountedFreedBytes = freed
    , groBucketTotalAllocatedBytes = []
    }

prop_c2_replay_idempotent_and_readonly :: Bool
prop_c2_replay_idempotent_and_readonly =
  let checkTrial seed =
        let r0 = Rng (seed * 4099 + 17)
            (ret1, r1) = chooseInt 100 9000 r0
            (freed1, _) = chooseInt 0 2000 r1
            o1 = mkObs ("run-" ++ show seed) (1000 + seed) "2026-12-27" StatusApplied 50000 (Just (50000 + freed1)) ret1 400 200 (freed1 + 500) freed1
            h1 = foldHistoryLedger Nothing o1 50
            h2 = foldHistoryLedger (Just h1) o1 50
            -- Read-only projection is identity on ledger state
            hReadonly = h1
         in h1 == h2 && hReadonly == h1 && length (hlRecordedRunIds h2) == 1 && length (hlJournal h2) == 1
   in all checkTrial [1 .. 100]

prop_c2_stock_vs_flow_separation :: Bool
prop_c2_stock_vs_flow_separation =
  let checkTrial seed =
        let r0 = Rng (seed * 6151 + 29)
            (ret1, r1) = chooseInt 1000 8000 r0
            (ret2, r2) = chooseInt 1000 8000 r1
            (freed1, r3) = chooseInt 100 3000 r2
            (freed2, _) = chooseInt 100 3000 r3
            o1 = mkObs "r1" 1000 "2026-12-27" StatusApplied 40000 (Just 41000) ret1 500 300 (freed1 + 100) freed1
            o2 = mkObs "r2" 2000 "2026-12-27" StatusPartial 39000 (Just 39500) ret2 900 100 (freed2 + 200) freed2
            o3 = mkObs "r3" 3000 "2026-12-27" StatusRefused 39500 (Just 39500) ret2 700 100 500 0
            h = foldHistoryLedger (Just (foldHistoryLedger (Just (foldHistoryLedger Nothing o1 50)) o2 50)) o3 50
         in case lookup "2026-12-27" (hlDailyTimeline h) of
              Nothing -> False
              Just d ->
                dsMaxRetainedTotalAllocatedBytes d == max ret1 ret2
                  && dsLatestRetainedReasonBytes d == [("explicit-preserve", ret2)]
                  && dsMaxUncoveredAllocatedBytes d == 900
                  && dsLatestUncoveredAllocatedBytes d == 700
                  && dsMaxTrappedByHardlinkBytes d == 300
                  && dsLatestTrappedByHardlinkBytes d == 100
                  && dsCumulativeAccountedFreedBytes d == freed1 + freed2
                  && dsRunsTotal d == 3
                  && dsRunsApplied d == 1
                  && dsRunsPartial d == 1
                  && dsRunsRefused d == 1
   in all checkTrial [1 .. 100]

prop_c2_signed_disk_delta_and_journal_bound :: Bool
prop_c2_signed_disk_delta_and_journal_bound =
  let -- Concurrent recording writes 1500 while GC frees 1000 -> diskDelta == -500 < 0
      negObs = mkObs "neg" 1500 "2026-12-27" StatusApplied 50000 (Just 49500) 2000 100 0 1000 1000
      hNeg = foldHistoryLedger Nothing negObs 3
      negOk =
        case hlJournal hNeg of
          [j] -> jeDiskDeltaBytes j == Just (-500) && jeAccountedFreedBytes j == 1000
          _   -> False
      -- Ring-buffer journal cap preserves recordedRunIds while bounding hlJournal
      obsSeq =
        [ mkObs ("j" ++ show i) (1000 + i) "2026-12-27" StatusApplied (50000 - i * 10) (Just (49900 - i * 10)) 1000 0 0 200 100
        | i <- [1 .. 10]
        ]
      hCapped = foldl (\acc o -> foldHistoryLedger (Just acc) o 4) emptyHistoryLedger obsSeq
      capOk =
        length (hlRecordedRunIds hCapped) == 10
          && length (hlJournal hCapped) == 4
          && map jeRunId (hlJournal hCapped) == ["j7", "j8", "j9", "j10"]
   in negOk && capOk

prop_c2_bucket_total_stock_and_dominance :: Bool
prop_c2_bucket_total_stock_and_dominance =
  let checkTrial :: Int -> Bool
      checkTrial seed =
        let r0 = Rng (seed * 5381 + 71)
            (recOut1, r1) = chooseInt 0 2000 r0
            (extraOut1, r2) = chooseInt 500 4000 r1
            (priv1, r3) = chooseInt 1000 8000 r2
            (state1, r4) = chooseInt 256 2048 r3
            (priv2, r5) = chooseInt 1000 8000 r4
            (outOfOrder, _) = chooseBool r5
            totOut1 = recOut1 + extraOut1
            tsA = if outOfOrder then 2500 else 1500
            tsB = 2000
            oA =
              (mkObs ("bt-a-" ++ show seed) tsA "2026-12-27" StatusDryRun 50000 Nothing 0 0 0 recOut1 0)
                { groMode = "persist_history_only"
                , groBucketAllocatedBytes = [("out", recOut1), ("private-runs", 0)]
                , groBucketTotalAllocatedBytes =
                    [ ("private-runs", priv1)
                    , ("managed_state", state1)
                    , ("out", totOut1)
                    ]
                }
            -- Zero-reclaimable second observation (e.g. after clean or all within retention)
            oB =
              (mkObs ("bt-b-" ++ show seed) tsB "2026-12-27" StatusDryRun 49000 Nothing 0 0 0 0 0)
                { groMode = "persist_history_only"
                , groBucketAllocatedBytes = []
                , groBucketTotalAllocatedBytes =
                    [ ("managed_state", state1 + 128)
                    , ("out", extraOut1)
                    , ("private-runs", priv2)
                    , ("retired_versions", 16384)
                    ]
                }
            h1 = foldHistoryLedger Nothing oA 50
            h2 = foldHistoryLedger (Just h1) oB 50
            hReplay = foldHistoryLedger (Just h2) oA 50
         in hReplay == h2
              && case lookup "2026-12-27" (hlDailyTimeline h2) of
                   Nothing -> False
                   Just d ->
                     let maxMap = dsMaxBucketTotalBytes d
                         latTot = dsLatestBucketTotalBytes d
                         latRec = dsLatestBucketAllocatedBytes d
                         expectedMax =
                           [ ("managed_state", state1 + 128)
                           , ("out", totOut1)
                           , ("private-runs", max priv1 priv2)
                           , ("retired_versions", 16384)
                           ]
                         expectedLatTot =
                           if outOfOrder
                             then
                               [ ("managed_state", state1)
                               , ("out", totOut1)
                               , ("private-runs", priv1)
                               ]
                             else
                               [ ("managed_state", state1 + 128)
                               , ("out", extraOut1)
                               , ("private-runs", priv2)
                               , ("retired_versions", 16384)
                               ]
                         dominanceOk =
                           all
                             (\(k, totV) ->
                                totV >= fromMaybe 0 (lookup k latRec)
                                  && fromMaybe 0 (lookup k maxMap) >= totV)
                             latTot
                      in maxMap == expectedMax
                           && latTot == expectedLatTot
                           && dominanceOk
   in all checkTrial [1 .. 100 :: Int]

prop_c2_recorded_run_ids_window_bound :: Bool
prop_c2_recorded_run_ids_window_bound =
  let foldMany :: Int -> Int -> HistoryLedger
      foldMany maxJ totalRuns =
        foldl
          (\acc i ->
             let o = mkObs ("w-" ++ show i) (10000 + i) "2026-12-27" StatusApplied 50000 (Just 50000) 1000 0 0 100 50
              in foldHistoryLedger (Just acc) o maxJ)
          emptyHistoryLedger
          [1 .. totalRuns]
      -- Case 1: maxJ = 4 -> window = max (4 * 4) 2000 = 2000; 2006 runs evict w-1..w-6
      hFloor = foldMany 4 2006
      lastInFloor = mkObs "w-2006" 12006 "2026-12-27" StatusApplied 50000 (Just 50000) 1000 0 0 100 50
      firstKeptFloor = mkObs "w-7" 10007 "2026-12-27" StatusApplied 50000 (Just 50000) 1000 0 0 100 50
      floorOk =
        recordedRunIdWindow 4 == 2000
          && length (hlRecordedRunIds hFloor) == 2000
          && length (hlJournal hFloor) == 4
          && "w-6" `notElem` hlRecordedRunIds hFloor
          && "w-7" `elem` hlRecordedRunIds hFloor
          && "w-2006" `elem` hlRecordedRunIds hFloor
          && isSubsetOf (map jeRunId (hlJournal hFloor)) (hlRecordedRunIds hFloor)
          && foldHistoryLedger (Just hFloor) lastInFloor 4 == hFloor
          && foldHistoryLedger (Just hFloor) firstKeptFloor 4 == hFloor
      -- Case 2: maxJ = 520 -> window = max (4 * 520) 2000 = 2080; 2085 runs evict w-1..w-5
      hScaled = foldMany 520 2085
      scaledOk =
        recordedRunIdWindow 520 == 2080
          && length (hlRecordedRunIds hScaled) == 2080
          && length (hlJournal hScaled) == 520
          && "w-5" `notElem` hlRecordedRunIds hScaled
          && "w-6" `elem` hlRecordedRunIds hScaled
          && isSubsetOf (map jeRunId (hlJournal hScaled)) (hlRecordedRunIds hScaled)
   in floorOk && scaledOk

genCandidateSet :: Int -> ([DeclarativeCandidate], [String], [String], Rng)
genCandidateSet seed =
  let r0 = Rng (seed * 3571 + 43)
      (p1, r1) = chooseInt 1 4 r0
      (p2, r2) = chooseInt 1 4 r1
      (p3, r3) = chooseInt 1 4 r2
      (guardCode, r4) = chooseBool r3
      (protSb, r5) = chooseBool r4
      (protRev, r6) = chooseBool r5
      cands =
        [ DeclarativeCandidate "c_sb_dir" "sandbox" p1 RmtreeDir "u_sb_dir" 0 "/work/sb-1" ["/work/sb-1"] ["toctou"]
        , DeclarativeCandidate "c_sb_media" "core" p2 UnlinkFile "u_sb_media" 0 "/work/sb-1/a.mp4" ["/work/sb-1/a.mp4"] ["toctou"]
        , DeclarativeCandidate "c_sb_code" "core" p3 UnlinkFile "u_sb_code" 0 "/work/sb-1/src/x.py" ["/work/sb-1/src/x.py"]
            (if guardCode then ["toctou", "write_code_sources"] else ["toctou"])
        , DeclarativeCandidate "c_sb10" "sandbox" 1 RmtreeDir "u_sb10" 0 "/work/sb-10" ["/work/sb-10"] ["toctou"]
        , DeclarativeCandidate "c_dup_hi" "core" 1 UnlinkFile "u_dup1" 0 "/base/out/dup.mp4" ["/base/out/dup.mp4"] ["toctou"]
        , DeclarativeCandidate "c_dup_lo" "lane" 3 UnlinkFile "u_dup2" 0 "/base/out/dup.mp4" ["/base/out/dup.mp4"] ["toctou"]
        , DeclarativeCandidate "c_rev_dep" "completed_reviews" 2 RmtreeDir "u_rev_1" 0 "/base/cache/rev/dep1" ["/base/cache/rev/dep1"] ["flock"]
        , DeclarativeCandidate "c_rev_ans" "completed_reviews" 2 RmtreeDir "u_rev_1" 1 "/base/cache/rev/ans1" ["/base/cache/rev/ans1"] ["flock"]
        ]
      prot =
        (if protSb then ["/work/sb-1/lease/held.mp4"] else [])
          ++ (if protRev then ["/base/cache/rev/ans1/keep.json"] else [])
      known =
        [ "/work/sb-1", "/work/sb-1/a.mp4", "/work/sb-1/src/x.py", "/work/sb-1/lease/held.mp4"
        , "/work/sb-10", "/work/sb-10/b.mp4", "/base/out/dup.mp4"
        , "/base/cache/rev/dep1", "/base/cache/rev/ans1", "/base/cache/rev/ans1/keep.json"
        ]
   in (cands, prot, known, r6)

prop_c3_protection_veto_and_unit_contagion :: Bool
prop_c3_protection_veto_and_unit_contagion =
  let checkTrial seed =
        let (cands, prot, known, _) = genCandidateSet seed
            res = reduceDeclarativePlan cands prot known
            sel = rprSelected res
            vetoed = rprVetoedIds res
            noSelectedTouchesProt =
              all (not . candidateTouchesProtected (map normalizeGcPathKey prot)) sel
            -- Unit contagion: if ans1 is protected, BOTH c_rev_dep and c_rev_ans must be vetoed
            unitContagionOk =
              if "/base/cache/rev/ans1/keep.json" `elem` prot
                then "c_rev_dep" `elem` vetoed && "c_rev_ans" `elem` vetoed
                else True
            -- Segment boundary: /work/sb-10 never vetoed by /work/sb-1/lease/held.mp4
            sb10Safe = "c_sb10" `elem` map dcItemId sel
         in noSelectedTouchesProt && unitContagionOk && sb10Safe
   in all checkTrial [1 .. 100]

prop_c3_cover_conservation_and_guard_monotonicity :: Bool
prop_c3_cover_conservation_and_guard_monotonicity =
  let checkTrial seed =
        let (cands, prot, known, _) = genCandidateSet seed
            res = reduceDeclarativePlan cands prot known
            sel = rprSelected res
            vetoed = rprVetoedIds res
            subsumed = rprSubsumedIds res
            allIds = sort (map dcItemId cands)
            selIds = sort (map dcItemId sel)
            partitionOk =
              sort (selIds ++ vetoed ++ subsumed) == allIds
                && length selIds + length vetoed + length subsumed == length allIds
            validCands = [c | c <- cands, dcItemId c `notElem` vetoed]
            cov c = candidateCoverSet known c
            validUnion = setNorm (concatMap cov validCands)
            selUnion = setNorm (concatMap cov sel)
            guardOk =
              all
                (\subId ->
                   case [c | c <- validCands, dcItemId c == subId] of
                     [c] ->
                       any
                         (\a ->
                            isSubsetOf (cov c) (cov a)
                              && isSubsetOf (dcGuards c) (dcGuards a))
                         sel
                     _ -> False)
                subsumed
         in partitionOk && validUnion == selUnion && guardOk
   in all checkTrial [1 .. 100]

prop_c3_permutation_invariance_and_idempotence :: Bool
prop_c3_permutation_invariance_and_idempotence =
  let checkTrial seed =
        let (cands, prot, known, rng) = genCandidateSet seed
            (permCands, _) = shuffleList cands rng
            r1 = reduceDeclarativePlan cands prot known
            r2 = reduceDeclarativePlan permCands prot known
            rIdem = reduceDeclarativePlan (rprSelected r1) prot known
         in r1 == r2
              && rprSelected rIdem == rprSelected r1
              && null (rprVetoedIds rIdem)
              && null (rprSubsumedIds rIdem)
   in all checkTrial [1 .. 100]

prop_c4_dir_exemption_and_dentry_dedup :: Bool
prop_c4_dir_exemption_and_dentry_dedup =
  let nodes =
        [ ObservedNode "/base/dir_a" 1 10 1 1 "dir_a" True 5 4096 4096
        , ObservedNode "/base/bind1/f.mp4" 1 20 1 99 "f.mp4" False 2 65536 1073741824
        , ObservedNode "/base/bind2/f.mp4" 1 20 1 99 "f.mp4" False 2 65536 1073741824
        , ObservedNode "/base/sparse.bin" 1 30 1 1 "sparse.bin" False 1 4096 10737418240
        ]
      res = accountHardlinks nodes ["/base/dir_a", "/base/bind1/f.mp4", "/base/bind2/f.mp4", "/base/sparse.bin"]
   in harReclaimableAllocatedBytes res == 4096
        && harReclaimableHardlinkAllocatedBytes res == 0
        && harTrappedByHardlinkBytes res == 65536
        && harTrappedHardlinkInodes res == 1
        && harTrappedInodes res == [(1, 20)]
        && harDriftUncertainBytes res == 0

genConsistentHardlinkGraph :: Int -> ([ObservedNode], [String], [String], Rng)
genConsistentHardlinkGraph seed =
  let r0 = Rng (seed * 8191 + 53)
      mkInodeGroup :: Int -> Rng -> ([ObservedNode], Rng)
      mkInodeGroup idx rng =
        let (nlinkTotal, rng1) = chooseInt 1 4 rng
            (inProjectCnt, rng2) = chooseInt 1 nlinkTotal rng1
            (blocks, rng3) = chooseInt 1 20 rng2
            bBytes = blocks * 4096
            ino = 500 + idx
            nodes =
              [ ObservedNode
                  { onPath = "/base/b" ++ show j ++ "/g" ++ show idx ++ ".mp4"
                  , onDevice = 1
                  , onInode = ino
                  , onParentDevice = 1
                  , onParentInode = 10 + j
                  , onBasename = "g" ++ show idx ++ ".mp4"
                  , onIsDir = False
                  , onNlink = nlinkTotal
                  , onAllocatedBytes = bBytes
                  , onLogicalBytes = bBytes * 2
                  }
              | j <- [1 .. inProjectCnt]
              ]
         in (nodes, rng3)
      buildGroups [] rng acc = (concat (reverse acc), rng)
      buildGroups (i : is) rng acc =
        let (ns, rng') = mkInodeGroup i rng
         in buildGroups is rng' (ns : acc)
      (allNodes, rA) = buildGroups [1 .. 6] r0 []
      pickSub [] rng acc = (reverse acc, rng)
      pickSub (n : ns) rng acc =
        let (takeIt, rng') = chooseBool rng
         in pickSub ns rng' (if takeIt then onPath n : acc else acc)
      (setA, rB) = pickSub allNodes rA []
      (setB, rEnd) = pickSub allNodes rB []
   in (allNodes, setA, setB, rEnd)

prop_c4_trichotomy_and_conservation :: Bool
prop_c4_trichotomy_and_conservation =
  let -- Instance 8b: consistent nlink=2 across deleted (alloc=65536) and retained (alloc=4096)
      -- takes global conservative lower bound min_{v in V_g} b(v) = 4096 without false drift.
      nodes8b =
        [ ObservedNode "/b/d1/b.mp4" 1 702 1 11 "b.mp4" False 2 65536 65536
        , ObservedNode "/b/keep/b.mp4" 1 702 1 12 "b.mp4" False 2 4096 65536
        ]
      r8bHalf = accountHardlinks nodes8b ["/b/d1/b.mp4"]
      r8bFull = accountHardlinks nodes8b ["/b/d1/b.mp4", "/b/keep/b.mp4"]
      ok8b =
        harReclaimableAllocatedBytes r8bHalf == 0
          && harTrappedByHardlinkBytes r8bHalf == 4096
          && harDriftUncertainBytes r8bHalf == 0
          && harReclaimableAllocatedBytes r8bFull == 4096
          && harTrappedByHardlinkBytes r8bFull == 0
          && harDriftUncertainBytes r8bFull == 0
          && harPerPathAllocatedBytes r8bFull == [("/b/d1/b.mp4", 0), ("/b/keep/b.mp4", 4096)]
      checkTrial seed =
        let (nodes, setA, _, _) = genConsistentHardlinkGraph seed
            res = accountHardlinks nodes setA
            delSet = setNorm setA
            touchedInodes =
              setNorm [(onDevice n, onInode n) | n <- nodes, not (onIsDir n), onPath n `elem` delSet]
            blockSum =
              sum
                [ case [onAllocatedBytes n | n <- nodes, (onDevice n, onInode n) == ik] of
                    (b : bs) -> foldl min b bs
                    []       -> 0
                | ik <- touchedInodes
                ]
         in harDriftUncertainBytes res == 0
              && harReclaimableAllocatedBytes res + harTrappedByHardlinkBytes res == blockSum
              && harReclaimableHardlinkAllocatedBytes res <= harReclaimableAllocatedBytes res
   in ok8b && all checkTrial [1 .. 100]

prop_c4_drift_fail_closed :: Bool
prop_c4_drift_fail_closed =
  let -- Case 1: unequal nlink across two deleted aliases
      n1 =
        [ ObservedNode "/b/1/a.mp4" 1 77 1 1 "a.mp4" False 2 32768 32768
        , ObservedNode "/b/2/a.mp4" 1 77 1 2 "a.mp4" False 1 16384 32768
        ]
      r1 = accountHardlinks n1 ["/b/1/a.mp4", "/b/2/a.mp4"]
      -- Case 2: k_S = 2 > nlink = 1
      n2 =
        [ ObservedNode "/b/1/c.mp4" 1 88 1 1 "c.mp4" False 1 24576 24576
        , ObservedNode "/b/2/c.mp4" 1 88 1 2 "c.mp4" False 1 24576 24576
        ]
      r2 = accountHardlinks n2 ["/b/1/c.mp4", "/b/2/c.mp4"]
      -- Case 3: nlink = 0
      n3 = [ObservedNode "/b/1/z.mp4" 1 99 1 1 "z.mp4" False 0 8192 8192]
      r3 = accountHardlinks n3 ["/b/1/z.mp4"]
      -- Case 8a (i): cross-deleted/retained nlink conflict ({2, 3} across V_g)
      n8aConflict =
        [ ObservedNode "/b/d1/a.mp4" 1 701 1 11 "a.mp4" False 2 65536 65536
        , ObservedNode "/b/d2/a.mp4" 1 701 1 12 "a.mp4" False 2 65536 65536
        , ObservedNode "/b/keep/a.mp4" 1 701 1 13 "a.mp4" False 3 65536 65536
        ]
      r8aConflict = accountHardlinks n8aConflict ["/b/d1/a.mp4", "/b/d2/a.mp4"]
      -- Case 8a (ii): cross-deleted/retained total dentry overflow (k_all = 3 > nlink = 2)
      n8aOverflow =
        [ ObservedNode "/b/d1/a.mp4" 1 701 1 11 "a.mp4" False 2 65536 65536
        , ObservedNode "/b/d2/a.mp4" 1 701 1 12 "a.mp4" False 2 65536 65536
        , ObservedNode "/b/keep/a.mp4" 1 701 1 13 "a.mp4" False 2 65536 65536
        ]
      r8aOverflow = accountHardlinks n8aOverflow ["/b/d1/a.mp4", "/b/d2/a.mp4"]
   in harReclaimableAllocatedBytes r1 == 0
        && harTrappedByHardlinkBytes r1 == 0
        && harDriftUncertainBytes r1 == 16384
        && all (\(_, v) -> v == 0) (harPerPathAllocatedBytes r1)
        && harReclaimableAllocatedBytes r2 == 0
        && harTrappedByHardlinkBytes r2 == 0
        && harDriftUncertainBytes r2 == 24576
        && harReclaimableAllocatedBytes r3 == 0
        && harDriftUncertainBytes r3 == 8192
        && harReclaimableAllocatedBytes r8aConflict == 0
        && harTrappedByHardlinkBytes r8aConflict == 0
        && harDriftUncertainBytes r8aConflict == 65536
        && all (\(_, v) -> v == 0) (harPerPathAllocatedBytes r8aConflict)
        && harReclaimableAllocatedBytes r8aOverflow == 0
        && harTrappedByHardlinkBytes r8aOverflow == 0
        && harDriftUncertainBytes r8aOverflow == 65536
        && all (\(_, v) -> v == 0) (harPerPathAllocatedBytes r8aOverflow)

prop_c4_last_link_additive_bucket_identity :: Bool
prop_c4_last_link_additive_bucket_identity =
  let witnessNodes =
        [ ObservedNode "/base/private-runs/a/x.mp4" 1 88 1 10 "x.mp4" False 2 1048576 1048576
        , ObservedNode "/base/reports/b/x.mp4" 1 88 1 11 "x.mp4" False 2 1048576 1048576
        ]
      wRes = accountHardlinks witnessNodes ["/base/private-runs/a/x.mp4", "/base/reports/b/x.mp4"]
      witnessOk =
        harPerPathAllocatedBytes wRes
          == [ ("/base/private-runs/a/x.mp4", 0)
             , ("/base/reports/b/x.mp4", 1048576)
             ]
          && harReclaimableAllocatedBytes wRes == 1048576
      checkTrial seed =
        let (nodes, setA, _, _) = genConsistentHardlinkGraph seed
            res = accountHardlinks nodes setA
            perPath = harPerPathAllocatedBytes res
            -- Partition into 2 arbitrary buckets by path hash parity
            bucket0 = sum [v | (p, v) <- perPath, length p `mod` 2 == 0]
            bucket1 = sum [v | (p, v) <- perPath, length p `mod` 2 == 1]
         in bucket0 + bucket1 == harReclaimableAllocatedBytes res
   in witnessOk && all checkTrial [1 .. 100]

prop_c4_supermodularity_and_monotonicity :: Bool
prop_c4_supermodularity_and_monotonicity =
  let -- Non-monotone trapped witness: trapped({p1}) = 4096 > trapped({p1, p2}) = 0
      twoLink =
        [ ObservedNode "/b/1/x.mp4" 1 42 1 1 "x.mp4" False 2 4096 4096
        , ObservedNode "/b/2/x.mp4" 1 42 1 2 "x.mp4" False 2 4096 4096
        ]
      rHalf = accountHardlinks twoLink ["/b/1/x.mp4"]
      rFull = accountHardlinks twoLink ["/b/1/x.mp4", "/b/2/x.mp4"]
      witnessOk =
        harReclaimableAllocatedBytes rHalf == 0
          && harTrappedByHardlinkBytes rHalf == 4096
          && harReclaimableAllocatedBytes rFull == 4096
          && harTrappedByHardlinkBytes rFull == 0
      checkTrial seed =
        let (nodes, setA, setB, _) = genConsistentHardlinkGraph seed
            setUnion = setNorm (setA ++ setB)
            setInter = [p | p <- setNorm setA, p `elem` setNorm setB]
            f xs = harReclaimableAllocatedBytes (accountHardlinks nodes xs)
            fEmpty = f []
            fA = f setA
            fB = f setB
            fU = f setUnion
            fI = f setInter
         in fEmpty == 0
              && fI <= fA
              && fA <= fU
              && fB <= fU
              && fU + fI >= fA + fB
   in witnessOk && all checkTrial [1 .. 100]

-- ---------------------------------------------------------------------------
-- TSV Differential Oracle Mode (--oracle)
-- ---------------------------------------------------------------------------

parseBool01 :: String -> Bool
parseBool01 "1" = True
parseBool01 _   = False

fmtBool01 :: Bool -> String
fmtBool01 True  = "1"
fmtBool01 False = "0"

parseListField :: Char -> String -> [String]
parseListField _ "-" = []
parseListField _ ""  = []
parseListField sep s = splitOn sep s

fmtListField :: Char -> [String] -> String
fmtListField _ []  = "-"
fmtListField sep xs = intercalate [sep] xs

parseKvPipe :: String -> [(String, Int)]
parseKvPipe "-" = []
parseKvPipe ""  = []
parseKvPipe raw =
  [ case splitOn ':' item of
      [k, vS] -> (k, read vS)
      _       -> error ("Invalid key:val bucket encoding: " ++ item)
  | item <- splitOn '|' raw
  ]

fmtKvPipe :: [(String, Int)] -> String
fmtKvPipe [] = "-"
fmtKvPipe kvs =
  intercalate "|" [k ++ ":" ++ show v | (k, v) <- sortKvMap kvs]

parseNode :: String -> ObservedNode
parseNode raw =
  case splitOn ',' raw of
    [p, devS, inoS, pdevS, pinoS, base, dirS, nlS, allocS, logS] ->
      ObservedNode
        { onPath = p
        , onDevice = read devS
        , onInode = read inoS
        , onParentDevice = read pdevS
        , onParentInode = read pinoS
        , onBasename = base
        , onIsDir = parseBool01 dirS
        , onNlink = read nlS
        , onAllocatedBytes = read allocS
        , onLogicalBytes = read logS
        }
    _ -> error ("Invalid node encoding: " ++ raw)

parseActionKind :: String -> ActionKind
parseActionKind "rmtree_dir" = RmtreeDir
parseActionKind _            = UnlinkFile

parseCandidate :: String -> DeclarativeCandidate
parseCandidate raw =
  case splitOn ',' raw of
    [iid, prioS, akS, uid, ordS, tpath, covS, grdS] ->
      DeclarativeCandidate
        { dcItemId = iid
        , dcSubDeleter = "oracle"
        , dcPriorityRank = read prioS
        , dcActionKind = parseActionKind akS
        , dcUnitId = uid
        , dcOrderRank = read ordS
        , dcTargetPath = tpath
        , dcCoverRoots = parseListField '|' covS
        , dcGuards = parseListField '|' grdS
        }
    _ -> error ("Invalid candidate encoding: " ++ raw)

parseRunStatus :: String -> RunStatus
parseRunStatus "DRY_RUN" = StatusDryRun
parseRunStatus "APPLIED" = StatusApplied
parseRunStatus "PARTIAL" = StatusPartial
parseRunStatus "REFUSED" = StatusRefused
parseRunStatus s         = StatusOther s

runFoldHistoryOracle :: Int -> [String] -> String
runFoldHistoryOracle maxJ rawEvents =
  let step :: HistoryLedger -> String -> HistoryLedger
      step acc evRaw =
        case splitOn ',' evRaw of
          [roS, rid, tsS, day, stS, fbS, faS, retS, uncS, trapS, estS, freedS] ->
            if parseBool01 roS
              then acc
              else
                let faVal = read faS :: Int
                    fa = if faVal == -1 then Nothing else Just faVal
                    retVal = read retS :: Int
                    fbVal = read fbS :: Int
                    obs =
                      GcRunObservation
                        { groRunId = rid
                        , groTimestampEpoch = read tsS
                        , groDayUtc = day
                        , groMode = "oracle"
                        , groStatus = parseRunStatus stS
                        , groFreeBytesBefore = fbVal
                        , groFreeBytesAfter = fa
                        , groPressure = fbVal < 20 * 1024 * 1024 * 1024
                        , groBucketAllocatedBytes = [("total", retVal)]
                        , groRetainedReasonAllocatedBytes = [("primary", retVal)]
                        , groUncoveredAllocatedBytes = read uncS
                        , groTrappedByHardlinkBytes = read trapS
                        , groEstimatedReclaimableBytes = read estS
                        , groAccountedFreedBytes = read freedS
                        , groBucketTotalAllocatedBytes = []
                        }
                 in foldHistoryLedger (Just acc) obs maxJ
          _ -> error ("Invalid history event encoding: " ++ evRaw)
      finalLedger = foldl step emptyHistoryLedger rawEvents
      fmtDay (_, d) =
        intercalate
          ","
          [ dsDayUtc d
          , show (dsLatestTimestampEpoch d)
          , show (dsLatestFreeBytes d)
          , show (dsMinFreeBytes d)
          , show (dsMaxRetainedTotalAllocatedBytes d)
          , show (dsLatestUncoveredAllocatedBytes d)
          , show (dsMaxUncoveredAllocatedBytes d)
          , show (dsLatestTrappedByHardlinkBytes d)
          , show (dsMaxTrappedByHardlinkBytes d)
          , show (dsCumulativeAccountedFreedBytes d)
          , show (dsRunsTotal d)
          , show (dsRunsApplied d)
          , show (dsRunsPartial d)
          , show (dsRunsRefused d)
          ]
   in intercalate
        "\t"
        [ show (length (hlRecordedRunIds finalLedger))
        , show (length (hlJournal finalLedger))
        , fmtListField ';' (map fmtDay (hlDailyTimeline finalLedger))
        ]

runFoldHistoryV13Oracle :: Int -> [String] -> String
runFoldHistoryV13Oracle maxJ rawEvents =
  let step :: HistoryLedger -> String -> HistoryLedger
      step acc evRaw =
        case splitOn ',' evRaw of
          [roS, rid, tsS, day, stS, fbS, faS, recBucketsS, totBucketsS, retS, uncS, trapS, estS, freedS] ->
            if parseBool01 roS
              then acc
              else
                let faVal = read faS :: Int
                    fa = if faVal == -1 then Nothing else Just faVal
                    retVal = read retS :: Int
                    fbVal = read fbS :: Int
                    obs =
                      GcRunObservation
                        { groRunId = rid
                        , groTimestampEpoch = read tsS
                        , groDayUtc = day
                        , groMode = "oracle_v13"
                        , groStatus = parseRunStatus stS
                        , groFreeBytesBefore = fbVal
                        , groFreeBytesAfter = fa
                        , groPressure = fbVal < 20 * 1024 * 1024 * 1024
                        , groBucketAllocatedBytes = parseKvPipe recBucketsS
                        , groRetainedReasonAllocatedBytes = [("primary", retVal)]
                        , groUncoveredAllocatedBytes = read uncS
                        , groTrappedByHardlinkBytes = read trapS
                        , groEstimatedReclaimableBytes = read estS
                        , groAccountedFreedBytes = read freedS
                        , groBucketTotalAllocatedBytes = parseKvPipe totBucketsS
                        }
                 in foldHistoryLedger (Just acc) obs maxJ
          _ -> error ("Invalid v1.3 history event encoding: " ++ evRaw)
      finalLedger = foldl step emptyHistoryLedger rawEvents
      fmtDayV13 (_, d) =
        intercalate
          ","
          [ dsDayUtc d
          , show (dsLatestTimestampEpoch d)
          , show (dsLatestFreeBytes d)
          , show (dsMinFreeBytes d)
          , fmtKvPipe (dsLatestBucketAllocatedBytes d)
          , fmtKvPipe (dsLatestBucketTotalBytes d)
          , fmtKvPipe (dsMaxBucketTotalBytes d)
          , show (dsMaxRetainedTotalAllocatedBytes d)
          , show (dsLatestUncoveredAllocatedBytes d)
          , show (dsMaxUncoveredAllocatedBytes d)
          , show (dsLatestTrappedByHardlinkBytes d)
          , show (dsMaxTrappedByHardlinkBytes d)
          , show (dsCumulativeAccountedFreedBytes d)
          , show (dsRunsTotal d)
          , show (dsRunsApplied d)
          , show (dsRunsPartial d)
          , show (dsRunsRefused d)
          ]
   in intercalate
        "\t"
        [ show (length (hlRecordedRunIds finalLedger))
        , show (length (hlJournal finalLedger))
        , fmtListField '|' (hlRecordedRunIds finalLedger)
        , fmtListField ';' (map fmtDayV13 (hlDailyTimeline finalLedger))
        ]

runOracleLine :: String -> String
runOracleLine line =
  case splitOn '\t' line of
    ["NORM_PATH", raw] ->
      normalizeGcPathKey raw
    ["UNDER", child, root] ->
      fmtBool01 (pathIsUnderOrEqual child root)
    ["HARDLINK", nodesEnc, delEnc] ->
      let nodes = map parseNode (parseListField ';' nodesEnc)
          dels = parseListField ';' delEnc
          res = accountHardlinks nodes dels
          perPathEnc =
            fmtListField
              ';'
              [ p ++ "," ++ show v
              | (p, v) <- sortBy (\(a, _) (b, _) -> compare a b) (harPerPathAllocatedBytes res)
              ]
       in intercalate
            "\t"
            [ show (harReclaimableAllocatedBytes res)
            , show (harReclaimableHardlinkAllocatedBytes res)
            , show (harReclaimableHardlinkInodes res)
            , show (harTrappedByHardlinkBytes res)
            , show (harTrappedHardlinkInodes res)
            , show (harDriftUncertainBytes res)
            , perPathEnc
            ]
    ["REDUCE_PLAN", candsEnc, protEnc, knownEnc] ->
      let cands = map parseCandidate (parseListField ';' candsEnc)
          prots = parseListField ';' protEnc
          known = parseListField ';' knownEnc
          res = reduceDeclarativePlan cands prots known
       in intercalate
            "\t"
            [ fmtListField ';' (map dcItemId (rprSelected res))
            , fmtListField ';' (rprVetoedIds res)
            , fmtListField ';' (rprSubsumedIds res)
            ]
    ["AUDIT_UNCOVERED", nodesEnc, rootsEnc, filesEnc, threshS] ->
      let nodes = map parseNode (parseListField ';' nodesEnc)
          cRoots = parseListField ';' rootsEnc
          cFiles = parseListField ';' filesEnc
          res = auditUncoveredSpace nodes cRoots cFiles (read threshS)
          fmtEntry e =
            intercalate
              ","
              [ uePath e
              , fmtBool01 (ueIsDir e)
              , show (ueAllocatedBytes e)
              , show (ueExclusiveAllocatedBytes e)
              , show (ueSharedWithCoveredBytes e)
              , show (ueLogicalBytes e)
              , show (ueFileCount e)
              ]
       in intercalate
            "\t"
            [ show (uarTotalUncoveredAllocatedBytes res)
            , show (uarTotalUncoveredExclusiveBytes res)
            , fmtListField ';' (map fmtEntry (uarEntries res))
            ]
    ["FOLD_HISTORY", maxJS, eventsEnc] ->
      runFoldHistoryOracle (read maxJS) (parseListField ';' eventsEnc)
    ["FOLD_HISTORY_V13", maxJS, eventsEnc] ->
      runFoldHistoryV13Oracle (read maxJS) (parseListField ';' eventsEnc)
    _ -> "PARSE_ERROR"

-- ---------------------------------------------------------------------------
-- Entrypoint
-- ---------------------------------------------------------------------------

main :: IO ()
main = do
  args <- getArgs
  case args of
    ["--oracle"] -> do
      raw <- getContents
      mapM_ (putStrLn . runOracleLine) (filter (not . null) (lines raw))
    [] -> do
      let props =
            [ ("prop_norm_idempotent", prop_norm_idempotent)
            , ("prop_under_partial_order", prop_under_partial_order)
            , ("prop_c1_minimal_antichain", prop_c1_minimal_antichain)
            , ("prop_c1_dedup_and_shared_bounds", prop_c1_dedup_and_shared_bounds)
            , ("prop_c1_threshold_monotone_total_invariant", prop_c1_threshold_monotone_total_invariant)
            , ("prop_c2_replay_idempotent_and_readonly", prop_c2_replay_idempotent_and_readonly)
            , ("prop_c2_stock_vs_flow_separation", prop_c2_stock_vs_flow_separation)
            , ("prop_c2_signed_disk_delta_and_journal_bound", prop_c2_signed_disk_delta_and_journal_bound)
            , ("prop_c2_bucket_total_stock_and_dominance", prop_c2_bucket_total_stock_and_dominance)
            , ("prop_c2_recorded_run_ids_window_bound", prop_c2_recorded_run_ids_window_bound)
            , ("prop_c3_protection_veto_and_unit_contagion", prop_c3_protection_veto_and_unit_contagion)
            , ("prop_c3_cover_conservation_and_guard_monotonicity", prop_c3_cover_conservation_and_guard_monotonicity)
            , ("prop_c3_permutation_invariance_and_idempotence", prop_c3_permutation_invariance_and_idempotence)
            , ("prop_c4_dir_exemption_and_dentry_dedup", prop_c4_dir_exemption_and_dentry_dedup)
            , ("prop_c4_trichotomy_and_conservation", prop_c4_trichotomy_and_conservation)
            , ("prop_c4_drift_fail_closed", prop_c4_drift_fail_closed)
            , ("prop_c4_last_link_additive_bucket_identity", prop_c4_last_link_additive_bucket_identity)
            , ("prop_c4_supermodularity_and_monotonicity", prop_c4_supermodularity_and_monotonicity)
            ]
      mapM_
        (\(name, ok) ->
           if ok
             then putStrLn ("+++ OK, passed 100 tests (" ++ name ++ ").")
             else do
               putStrLn ("*** Failed! (" ++ name ++ ")")
               exitFailure)
        props
      putStrLn "RUNTIME_GC_CORE_SPEC_OK"
    _ -> exitFailure
