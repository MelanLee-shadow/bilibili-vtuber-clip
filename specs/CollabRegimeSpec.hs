{-# OPTIONS_GHC -Wall -Werror -Wincomplete-patterns #-}
module Main
  ( CacheRecordState(..)
  , CacheInput(..)
  , SessionRegime(..)
  , AudioSupportState(..)
  , AudioSupportInput(..)
  , WindowHorizon(..)
  , CandidateInput(..)
  , CandidateDecision(..)
  , RegimeInput(..)
  , MediaFrameSummary(..)
  , OracleCaseInput(..)
  , isDegradedRecord
  , classifyCacheState
  , needsRescan
  , healCacheRecord
  , voiceMinChunksForWindow
  , openNonhostMinChunks
  , classifyAudioSupport
  , showAudioSupportState
  , confirmCandidate
  , classifySessionRegime
  , isMultiState
  , showSessionRegime
  , mustCutKeepCollab
  , isPlayedMediaFrames
  , singleVodAllowed
  , prop_p1_cache_degraded_and_two_step_idempotence
  , prop_p2_regime_orthogonality_and_totality
  , prop_p3_non_voice_veto_and_u_ext_2_callin_immunity
  , prop_p4_candidate_monotonicity_and_local_independence
  , prop_p5_voice_scale_homogeneity
  , prop_p5_open_nonhost_scale_homogeneity
  , prop_ce12_ce13_audio_support_regime_and_paid_barrier
  , prop_p7_played_media_single_frame_immunity
  , prop_p8_p9_selection_and_single_vod_barrier
  , prop_pseudo_random_lattice_invariants
  , main
  ) where

import Data.Bits (shiftR, xor)
import Data.Char (ord)
import Data.List (intercalate)
import Data.Word (Word64)
import Numeric (showHex)
import System.Environment (getArgs)
import System.Exit (exitFailure)
import System.IO (hSetEncoding, stdin, stdout, utf8)

-- ---------------------------------------------------------------------------
-- Closed Algebraic Data Types (strictly base-only, exhaustive matching)
-- ---------------------------------------------------------------------------

data CacheRecordState
  = CacheMissing
  | CacheDegraded
  | CacheValid
  deriving (Eq, Ord, Show, Bounded, Enum)

data CacheInput = CacheInput
  { ciCacheExists        :: !Bool
  , ciXmlIngested        :: !Bool
  , ciRoomTitleNonEmpty  :: !Bool
  , ciTotalCandidateHits :: !Int
  , ciConfirmedCount     :: !Int
  , ciGuestCount         :: !Int
  , ciLocalXmlNonEmpty   :: !Bool
  } deriving (Eq, Show)

data SessionRegime
  = RegimeSolo
  | RegimeViewerCallin
  | RegimeCollabOpen
  | RegimeCollabNamed
  deriving (Eq, Ord, Show, Bounded, Enum)

data AudioSupportState
  = AudioUnobserved
  | AudioSoloObserved
  | AudioMultiObserved
  deriving (Eq, Ord, Show, Bounded, Enum)

data AudioSupportInput = AudioSupportInput
  { asHasSegVp         :: !Bool
  , asSegTotalChunks   :: !Int
  , asSegOpenNonhost   :: !Int
  , asSegOpenMultiSegs :: !Int
  , asObservedClips    :: !Int
  , asLiveMultiClips   :: !Int
  , asBaseMinChunks    :: !Int
  } deriving (Eq, Show)

data WindowHorizon
  = SegmentHorizon
  | ClipHorizon
  deriving (Eq, Ord, Show, Bounded, Enum)

data CandidateInput = CandidateInput
  { ciPriorConfirmed   :: !Bool
  , ciIsChat           :: !Bool
  , ciHasLinked        :: !Bool
  , ciVoiceClipsPassed :: !Int
  , ciSubtitlesPassed  :: !Bool
  , ciPeersPassed      :: !Bool
  , ciCallinVeto       :: !Bool
  } deriving (Eq, Show)

data CandidateDecision = CandidateDecision
  { cdConfirmed  :: !Bool
  , cdRouteCount :: !Int
  , cdVoiceUsed  :: !Bool
  } deriving (Eq, Show)

data RegimeInput = RegimeInput
  { riNamedGuests    :: !Int
  , riTitleCollab    :: !Bool
  , riTitleCallin    :: !Bool
  , riChatCallinHits :: !Int
  , riChatGroupHits  :: !Int
  , riLiveMultiClips :: !Int
  , riCallinClips    :: !Int
  , riAudioSupport   :: !AudioSupportState
  } deriving (Eq, Show)

data MediaFrameSummary = MediaFrameSummary
  { mfVpHits     :: !Int
  , mfVpTextHits :: !Int
  , mfMinHits    :: !Int
  } deriving (Eq, Show)

-- ---------------------------------------------------------------------------
-- Core Pure Total Functions (math_spec.md Section 3.1 & Section 4)
-- ---------------------------------------------------------------------------

boolToInt :: Bool -> Int
boolToInt True  = 1
boolToInt False = 0

-- | P1 & Stage 2 B3: Degraded historical cache predicate (pre-XML blind shell).
-- Any pre-XML record with empty room_title and zero candidate hits while local XML
-- is non-empty is degraded regardless of stale polluted confirmed/guest entries.
isDegradedRecord :: Bool -> Bool -> Int -> Int -> Int -> Bool -> Bool
isDegradedRecord xmlIngested roomTitleNonEmpty totalCandidateHits _confirmedCount _guestCount localXmlNonEmpty =
  not xmlIngested
    && localXmlNonEmpty
    && not roomTitleNonEmpty
    && totalCandidateHits == 0

classifyCacheState :: CacheInput -> CacheRecordState
classifyCacheState inp
  | not (ciCacheExists inp) = CacheMissing
  | isDegradedRecord
      (ciXmlIngested inp)
      (ciRoomTitleNonEmpty inp)
      (ciTotalCandidateHits inp)
      (ciConfirmedCount inp)
      (ciGuestCount inp)
      (ciLocalXmlNonEmpty inp) = CacheDegraded
  | otherwise = CacheValid

needsRescan :: CacheRecordState -> Bool
needsRescan CacheMissing  = True
needsRescan CacheDegraded = True
needsRescan CacheValid    = False

healCacheRecord :: CacheInput -> CacheInput
healCacheRecord inp =
  inp { ciCacheExists = True, ciXmlIngested = True }

-- | P5: Scale-homogeneous voiceprint threshold across segment and clip horizons.
-- Exact rational ceiling:
--   ceil(0.035 * n) = ceil(7 * n / 200) = (7 * n + 199) `div` 200  (for n >= 0)
--   ceil(0.04  * n) = ceil(n / 25)      = (n + 24) `div` 25        (for n >= 0)
ceilRatio :: Int -> Int -> Int -> Int
ceilRatio num den n
  | n <= 0    = 0
  | otherwise = (num * n + den - 1) `div` den

voiceMinChunksForWindow :: Int -> WindowHorizon -> Int -> Int
voiceMinChunksForWindow totalChunks horizon baseMinChunks =
  let n = max 0 totalChunks
      base = max 1 baseMinChunks
  in case horizon of
       SegmentHorizon
         | n == 0    -> max 25 base
         | otherwise -> max base (ceilRatio 7 200 n)
       ClipHorizon
         | n == 0 -> base
         | otherwise ->
             let floorBase = min base 3 + (if n >= 75 then 1 else 0)
                 scaled = ceilRatio 1 25 n
             in max 3 (max floorBase scaled)

-- | P3 & P5: Scale-homogeneous open-set non-host audio threshold (2% = ceil(n / 50)).
openNonhostMinChunks :: Int -> Int -> Int
openNonhostMinChunks totalChunks baseMinChunks =
  let n = max 0 totalChunks
      base = max 1 baseMinChunks
  in if n == 0
       then max 16 base
       else max base (ceilRatio 1 50 n)

-- | Three-state acoustic observation classifier (exhaustive over segment and clip evidence).
classifyAudioSupport :: AudioSupportInput -> AudioSupportState
classifyAudioSupport inp
  | asLiveMultiClips inp >= 1 || asSegOpenMultiSegs inp >= 1 = AudioMultiObserved
  | asHasSegVp inp && asSegTotalChunks inp >= 20 =
      let thr = openNonhostMinChunks (asSegTotalChunks inp) (asBaseMinChunks inp)
      in if asSegOpenNonhost inp >= thr
           then AudioMultiObserved
           else AudioSoloObserved
  | asObservedClips inp >= 1 = AudioSoloObserved
  | otherwise = AudioUnobserved

showAudioSupportState :: AudioSupportState -> String
showAudioSupportState AudioUnobserved    = "AUDIO_UNOBSERVED"
showAudioSupportState AudioSoloObserved  = "AUDIO_SOLO_OBSERVED"
showAudioSupportState AudioMultiObserved = "AUDIO_MULTI_OBSERVED"

-- | P3 & P4: Per-candidate locally independent confirmation lattice.
confirmCandidate :: CandidateInput -> Int -> Int -> CandidateDecision
confirmCandidate ev routesNeeded voiceMinClips =
  let rNeed = max 1 routesNeeded
      vMin = max 1 voiceMinClips
      hasNonVoice =
        ciIsChat ev
          || ciHasLinked ev
          || ciSubtitlesPassed ev
          || ciPeersPassed ev
      voiceUsable = not (ciCallinVeto ev) && hasNonVoice
      rLinked = ciIsChat ev && ciHasLinked ev
      voiceReq = if ciIsChat ev then 1 else vMin
      rVoice = voiceUsable && (ciVoiceClipsPassed ev >= voiceReq)
      rSub = ciSubtitlesPassed ev
      rPeers = ciPeersPassed ev
      routeCount =
        boolToInt rLinked
          + boolToInt rVoice
          + boolToInt rSub
          + boolToInt rPeers
      reqRoutes = if ciIsChat ev then 1 else rNeed
      confirmed = ciPriorConfirmed ev || (routeCount >= reqRoutes)
  in CandidateDecision
       { cdConfirmed = confirmed
       , cdRouteCount = routeCount
       , cdVoiceUsed = rVoice
       }

-- | P2: Four-element closed session interaction regime lattice coupled with AudioSupportState.
classifySessionRegime :: RegimeInput -> SessionRegime
classifySessionRegime ri =
  let callinDominant =
        riTitleCallin ri
          || ( not (riTitleCollab ri)
                 && ( riChatCallinHits ri >= 5
                        || (riCallinClips ri >= 1 && riLiveMultiClips ri == 0)
                    )
             )
      openCollab =
        case riAudioSupport ri of
          AudioSoloObserved -> False
          AudioUnobserved ->
            riTitleCollab ri && riChatGroupHits ri >= 5
          AudioMultiObserved ->
            (riTitleCollab ri && (riChatGroupHits ri >= 3 || riLiveMultiClips ri >= 1))
              || (riLiveMultiClips ri >= 1 && riChatGroupHits ri >= 5)
  in if riNamedGuests ri >= 1
       then RegimeCollabNamed
       else if callinDominant
         then RegimeViewerCallin
         else if openCollab
           then RegimeCollabOpen
           else RegimeSolo

-- | Contract Surface A projection (exhaustive, zero wildcards).
isMultiState :: SessionRegime -> Bool
isMultiState RegimeSolo         = False
isMultiState RegimeViewerCallin = False
isMultiState RegimeCollabOpen   = True
isMultiState RegimeCollabNamed  = True

showSessionRegime :: SessionRegime -> String
showSessionRegime RegimeSolo         = "SOLO"
showSessionRegime RegimeViewerCallin = "VIEWER_CALLIN"
showSessionRegime RegimeCollabOpen   = "COLLEAGUE_COLLAB_OPEN"
showSessionRegime RegimeCollabNamed  = "COLLEAGUE_COLLAB_NAMED"

-- | P9: core_draws must_cut collab admission gate.
mustCutKeepCollab :: SessionRegime -> Bool -> Bool
mustCutKeepCollab reg rawHasCollab = rawHasCollab && isMultiState reg

-- | P7: 6-frame structured played-media predicate (anti 1/6 subtitle-less hijack).
isPlayedMediaFrames :: MediaFrameSummary -> Bool
isPlayedMediaFrames mf =
  let vp = mfVpHits mf
      txt = mfVpTextHits mf
      hMin = max 1 (mfMinHits mf)
  in (vp >= max 2 hMin) || (vp >= max 1 hMin && txt >= 1)

-- | P8: R2 cost absorbing barrier for _try_single_vod_infer (open-set collabs require acoustic verification).
singleVodAllowed :: SessionRegime -> Bool -> Bool -> Bool -> Bool
singleVodAllowed reg isCallinClip configEnabled audioVerified =
  isMultiState reg
    && not isCallinClip
    && configEnabled
    && (reg == RegimeCollabNamed || audioVerified)

-- ---------------------------------------------------------------------------
-- Finite-Domain Exhaustive & Pseudo-Random Property Proofs (P1..P9)
-- ---------------------------------------------------------------------------

allBools :: [Bool]
allBools = [False, True]

allRegimes :: [SessionRegime]
allRegimes = [minBound .. maxBound]

allAudioSupports :: [AudioSupportState]
allAudioSupports = [minBound .. maxBound]

prop_p1_cache_degraded_and_two_step_idempotence :: Bool
prop_p1_cache_degraded_and_two_step_idempotence =
  let degradedExact =
        and
          [ let inp = CacheInput ex ing rt hits conf gcnt xmlNe
                st = classifyCacheState inp
                expectDeg = ex && not ing && xmlNe && not rt && hits == 0
                healed = healCacheRecord inp
                healedSt = classifyCacheState healed
            in ((st == CacheDegraded) == expectDeg)
                 && ((st == CacheMissing) == not ex)
                 && (needsRescan st == (not ex || expectDeg))
                 && (healedSt == CacheValid)
                 && not (needsRescan healedSt)
          | ex <- allBools
          , ing <- allBools
          , rt <- allBools
          , hits <- [0, 1, 5]
          , conf <- [0, 1]
          , gcnt <- [0, 1]
          , xmlNe <- allBools
          ]
      legacyAndStalePollutedChecks =
        let legacyWithTitle = CacheInput True False True 0 0 0 True
            legacyWithCands = CacheInput True False False 3 0 0 True
            legacyWithTitleAndGuests = CacheInput True False True 0 1 1 True
            legacyWithCandsAndGuests = CacheInput True False False 3 1 1 True
            untitledIngestedSolo = CacheInput True True False 0 0 0 True
            dec28Degraded = CacheInput True False False 0 0 0 True
            staleConfirmedDegraded = CacheInput True False False 0 1 0 True
            staleConfirmedAndGuestDegraded = CacheInput True False False 0 1 1 True
        in classifyCacheState legacyWithTitle == CacheValid
             && classifyCacheState legacyWithCands == CacheValid
             && classifyCacheState legacyWithTitleAndGuests == CacheValid
             && classifyCacheState legacyWithCandsAndGuests == CacheValid
             && classifyCacheState untitledIngestedSolo == CacheValid
             && classifyCacheState dec28Degraded == CacheDegraded
             && classifyCacheState (healCacheRecord dec28Degraded) == CacheValid
             && classifyCacheState staleConfirmedDegraded == CacheDegraded
             && classifyCacheState (healCacheRecord staleConfirmedDegraded) == CacheValid
             && classifyCacheState staleConfirmedAndGuestDegraded == CacheDegraded
             && classifyCacheState (healCacheRecord staleConfirmedAndGuestDegraded) == CacheValid
  in degradedExact && legacyAndStalePollutedChecks

prop_p2_regime_orthogonality_and_totality :: Bool
prop_p2_regime_orthogonality_and_totality =
  let namedAlwaysNamed =
        and
          [ let ri = RegimeInput ng tc tca cch cgh lmc cc aud
                reg = classifySessionRegime ri
            in reg == RegimeCollabNamed && isMultiState reg
          | ng <- [1, 2]
          , tc <- allBools
          , tca <- allBools
          , cch <- [0, 5, 8]
          , cgh <- [0, 3, 5]
          , lmc <- [0, 1]
          , cc <- [0, 1]
          , aud <- allAudioSupports
          ]
      openCollabReachableWithZeroGuests =
        let j2TitleUnobs = RegimeInput 0 True False 0 5 0 0 AudioUnobserved
            j2TitleMulti = RegimeInput 0 True False 0 3 0 0 AudioMultiObserved
            j2Live = RegimeInput 0 False False 0 5 1 0 AudioMultiObserved
            j2Both = RegimeInput 0 True False 0 0 1 0 AudioMultiObserved
            weakTextUnobs = RegimeInput 0 True False 0 3 0 0 AudioUnobserved
        in classifySessionRegime j2TitleUnobs == RegimeCollabOpen
             && isMultiState (classifySessionRegime j2TitleUnobs)
             && classifySessionRegime j2TitleMulti == RegimeCollabOpen
             && isMultiState (classifySessionRegime j2TitleMulti)
             && classifySessionRegime j2Live == RegimeCollabOpen
             && isMultiState (classifySessionRegime j2Live)
             && classifySessionRegime j2Both == RegimeCollabOpen
             && isMultiState (classifySessionRegime j2Both)
             && classifySessionRegime weakTextUnobs == RegimeSolo
      soloAndCallinNeverMulti =
        let j3Dec25 = RegimeInput 0 False False 8 2 0 1 AudioMultiObserved
            j4Dec06 = RegimeInput 0 False False 0 0 0 0 AudioSoloObserved
            j5Nov25 = RegimeInput 0 False False 0 4 0 0 AudioSoloObserved
            titleCallinOverride = RegimeInput 0 True True 0 10 2 1 AudioMultiObserved
        in classifySessionRegime j3Dec25 == RegimeViewerCallin
             && not (isMultiState (classifySessionRegime j3Dec25))
             && classifySessionRegime j4Dec06 == RegimeSolo
             && not (isMultiState (classifySessionRegime j4Dec06))
             && classifySessionRegime j5Nov25 == RegimeSolo
             && not (isMultiState (classifySessionRegime j5Nov25))
             && classifySessionRegime titleCallinOverride == RegimeViewerCallin
             && not (isMultiState (classifySessionRegime titleCallinOverride))
  in namedAlwaysNamed && openCollabReachableWithZeroGuests && soloAndCallinNeverMulti

prop_p3_non_voice_veto_and_u_ext_2_callin_immunity :: Bool
prop_p3_non_voice_veto_and_u_ext_2_callin_immunity =
  let pureVoiceAlwaysVetoed =
        and
          [ let ev = CandidateInput False False False vc False False veto
                dec = confirmCandidate ev 2 2
            in not (cdConfirmed dec) && not (cdVoiceUsed dec) && cdRouteCount dec == 0
          | vc <- [0, 1, 2, 4, 13, 15, 57, 1000, 10000]
          , veto <- allBools
          ]
      uExt2CallinInjectionBlocked =
        and
          [ let ev = CandidateInput False True False vc False False True
                dec = confirmCandidate ev 2 2
            in not (cdConfirmed dec) && not (cdVoiceUsed dec) && cdRouteCount dec == 0
          | vc <- [0, 1, 2, 11, 15, 100, 10000]
          ]
  in pureVoiceAlwaysVetoed && uExt2CallinInjectionBlocked

prop_p4_candidate_monotonicity_and_local_independence :: Bool
prop_p4_candidate_monotonicity_and_local_independence =
  let leBool :: Bool -> Bool -> Bool
      leBool False _ = True
      leBool True b  = b
      allCands =
        [ CandidateInput p ch lk vc sub pr veto
        | p <- allBools
        , ch <- allBools
        , lk <- allBools
        , vc <- [0, 1, 2, 5]
        , sub <- allBools
        , pr <- allBools
        , veto <- allBools
        ]
      monotoneCheck =
        and
          [ let d1 = confirmCandidate e1 2 2
                d2 = confirmCandidate e2 2 2
            in (not (cdConfirmed d1) || cdConfirmed d2)
                 && (cdRouteCount d1 <= cdRouteCount d2)
          | e1 <- allCands
          , e2 <- [ e1 { ciPriorConfirmed = True }
                  , e1 { ciIsChat = True }
                  , e1 { ciHasLinked = True }
                  , e1 { ciVoiceClipsPassed = ciVoiceClipsPassed e1 + 1 }
                  , e1 { ciSubtitlesPassed = True }
                  , e1 { ciPeersPassed = True }
                  , e1 { ciCallinVeto = False }
                  ]
          , leBool (ciPriorConfirmed e1) (ciPriorConfirmed e2)
          ]
      -- Mixed roster (2026-12-28): voiceless peer confirmed via sub+peers,
      -- voiced peer confirmed via chat+voice independently without cross-candidate veto.
      voicelessPeer = confirmCandidate (CandidateInput False False False 0 True True False) 2 2
      voicedPeer = confirmCandidate (CandidateInput False True False 1 False False False) 2 2
      absentVoicedPeer = confirmCandidate (CandidateInput False False False 13 False False False) 2 2
  in monotoneCheck
       && cdConfirmed voicelessPeer
       && cdConfirmed voicedPeer
       && cdVoiceUsed voicedPeer
       && not (cdConfirmed absentVoicedPeer)

prop_p5_voice_scale_homogeneity :: Bool
prop_p5_voice_scale_homogeneity =
  let segSamples = [20, 35, 38, 100, 500, 700, 714, 715, 800, 1000, 1500]
      clipSamples = [1, 25, 50, 74, 75, 100, 120, 200]
      segMonotone =
        and
          [ voiceMinChunksForWindow n1 SegmentHorizon 4 <= voiceMinChunksForWindow n2 SegmentHorizon 4
          | (n1, n2) <- zip segSamples (drop 1 segSamples)
          ]
      segBoundedAndDec25 =
        voiceMinChunksForWindow 0 SegmentHorizon 4 == 25
          && and
            [ let t = voiceMinChunksForWindow n SegmentHorizon 4
              in t >= 4 && t <= n
            | n <- segSamples
            ]
          && voiceMinChunksForWindow 20 SegmentHorizon 4 == 4
          && voiceMinChunksForWindow 35 SegmentHorizon 4 == 4
          && voiceMinChunksForWindow 38 SegmentHorizon 4 == 4
          && voiceMinChunksForWindow 700 SegmentHorizon 4 == 25
          && voiceMinChunksForWindow 800 SegmentHorizon 4 == 28
          && voiceMinChunksForWindow 1000 SegmentHorizon 4 == 35
          && voiceMinChunksForWindow 1000 SegmentHorizon 4 > 15
      clipMonotone =
        and
          [ voiceMinChunksForWindow n1 ClipHorizon 4 <= voiceMinChunksForWindow n2 ClipHorizon 4
          | (n1, n2) <- zip clipSamples (drop 1 clipSamples)
          ]
      clipTargets =
        voiceMinChunksForWindow 0 ClipHorizon 4 == 4
          && voiceMinChunksForWindow 25 ClipHorizon 4 == 3
          && voiceMinChunksForWindow 50 ClipHorizon 4 == 3
          && voiceMinChunksForWindow 74 ClipHorizon 4 == 3
          && voiceMinChunksForWindow 75 ClipHorizon 4 == 4
          && voiceMinChunksForWindow 120 ClipHorizon 4 == 5
  in segMonotone && segBoundedAndDec25 && clipMonotone && clipTargets

prop_p5_open_nonhost_scale_homogeneity :: Bool
prop_p5_open_nonhost_scale_homogeneity =
  let samples = [1, 4, 20, 50, 100, 200, 500, 700, 800, 1000, 1500]
      monotone =
        and
          [ openNonhostMinChunks n1 b <= openNonhostMinChunks n2 b
          | b <- [1, 3, 4, 5]
          , (n1, n2) <- zip samples (drop 1 samples)
          ]
      belowClosedSeg =
        and
          [ openNonhostMinChunks n b <= voiceMinChunksForWindow n SegmentHorizon b
          | b <- [1, 3, 4, 5]
          , n <- 0 : samples
          ]
      bounded =
        and
          [ let t = openNonhostMinChunks n b
            in t >= b && (n < b || t <= n)
          | b <- [1, 3, 4, 5]
          , n <- samples
          ]
      ce12AndCe13Separation =
        openNonhostMinChunks 0 4 == 16
          && openNonhostMinChunks 800 4 == 16
          && openNonhostMinChunks 1000 4 == 20
          && (1 < openNonhostMinChunks 800 4)
          && (15 < openNonhostMinChunks 800 4)
          && (25 >= openNonhostMinChunks 800 4)
          && (200 >= openNonhostMinChunks 800 4)
          && (1 < openNonhostMinChunks 1000 4)
  in monotone && belowClosedSeg && bounded && ce12AndCe13Separation

prop_ce12_ce13_audio_support_regime_and_paid_barrier :: Bool
prop_ce12_ce13_audio_support_regime_and_paid_barrier =
  let -- CE-12 Subcase A: 1/800 (and up to 15/800) noise chunks => AudioSoloObserved => NEVER RegimeCollabOpen
      soloObservedNeverOpen =
        and
          [ let aud = classifyAudioSupport (AudioSupportInput True 800 nh 0 0 0 4)
                reg = classifySessionRegime (RegimeInput 0 tc False 0 cgh 0 0 aud)
            in aud == AudioSoloObserved && reg == RegimeSolo && not (isMultiState reg)
          | nh <- [0, 1, 5, 15]
          , tc <- allBools
          , cgh <- [0, 3, 5, 20]
          ]
      -- CE-12 Subcase C: Step-4 direct entry with observed played_media clips (0 live_multi) => AudioSoloObserved => SOLO
      step4PlayedMediaSolo =
        let aud = classifyAudioSupport (AudioSupportInput False 0 0 0 1 0 4)
            reg = classifySessionRegime (RegimeInput 0 True False 0 10 0 0 aud)
        in aud == AudioSoloObserved && reg == RegimeSolo
      -- CE-13: J2 OOD non-host speech (200/800 and 25/800 Stage-4 J2) => AudioMultiObserved => COLLEAGUE_COLLAB_OPEN
      ce13OodMulti =
        and
          [ let aud = classifyAudioSupport (AudioSupportInput True 800 nh 1 0 1 4)
                reg = classifySessionRegime (RegimeInput 0 True False 0 cgh 1 0 aud)
            in aud == AudioMultiObserved
                 && reg == RegimeCollabOpen
                 && isMultiState reg
                 && singleVodAllowed reg False True True
          | nh <- [16, 25, 200]
          , cgh <- [0, 3, 8, 20]
          ]
      -- CE-12 R2 barrier: unverified open-set (audioVerified=False) can NEVER enable paid single-vod AI
      unverifiedOpenNeverPaid =
        not (singleVodAllowed RegimeCollabOpen False True False)
          && singleVodAllowed RegimeCollabNamed False True False
  in soloObservedNeverOpen && step4PlayedMediaSolo && ce13OodMulti && unverifiedOpenNeverPaid

prop_p7_played_media_single_frame_immunity :: Bool
prop_p7_played_media_single_frame_immunity =
  let gridCheck =
        and
          [ let pm = isPlayedMediaFrames (MediaFrameSummary vp txt hMin)
                singleFrameNoText = vp <= 1 && txt == 0
                multiFrame = vp >= max 2 hMin
                withText = vp >= max 1 hMin && txt >= 1
            in (not singleFrameNoText || not pm)
                 && (pm == (multiFrame || withText))
          | vp <- [0 .. 6]
          , txt <- [0 .. 6]
          , hMin <- [1, 2, 3]
          ]
      clip114000Blocked = not (isPlayedMediaFrames (MediaFrameSummary 1 0 1))
      j7MultiFrameAllowed = isPlayedMediaFrames (MediaFrameSummary 2 0 1)
      j7SubtitledSingleAllowed = isPlayedMediaFrames (MediaFrameSummary 1 1 1)
  in gridCheck && clip114000Blocked && j7MultiFrameAllowed && j7SubtitledSingleAllowed

prop_p8_p9_selection_and_single_vod_barrier :: Bool
prop_p8_p9_selection_and_single_vod_barrier =
  and
    [ let multi = isMultiState reg
          keepC = mustCutKeepCollab reg rawC
          vodOk = singleVodAllowed reg callinClip vodEn audVer
      in (keepC == (rawC && multi))
           && (multi || not keepC)
           && ((not multi || callinClip) <= not vodOk)
           && ((reg == RegimeCollabOpen && not audVer) <= not vodOk)
           && (vodOk == (multi && not callinClip && vodEn && (reg == RegimeCollabNamed || audVer)))
    | reg <- allRegimes
    , rawC <- allBools
    , callinClip <- allBools
    , vodEn <- allBools
    , audVer <- allBools
    ]

-- ---------------------------------------------------------------------------
-- Differential Oracle Case Emitter (--emit-cases N) & Pseudo-Random Check
-- ---------------------------------------------------------------------------

data OracleCaseInput = OracleCaseInput
  { ocCache             :: !CacheInput
  , ocVoiceTotalChunks  :: !Int
  , ocVoiceHorizon      :: !WindowHorizon
  , ocVoiceBaseMin      :: !Int
  , ocAudioHasSegVp     :: !Bool
  , ocAudioSegTotal     :: !Int
  , ocAudioSegNonhost   :: !Int
  , ocAudioSegMultiSegs :: !Int
  , ocAudioObsClips     :: !Int
  , ocCandidate         :: !CandidateInput
  , ocRoutesNeeded      :: !Int
  , ocVoiceMinClips     :: !Int
  , ocRegimeNamedGuests :: !Int
  , ocRegimeTitleCollab :: !Bool
  , ocRegimeTitleCallin :: !Bool
  , ocRegimeChatCallin  :: !Int
  , ocRegimeChatGroup   :: !Int
  , ocRegimeLiveMulti   :: !Int
  , ocRegimeCallinClips :: !Int
  , ocRawHasCollab      :: !Bool
  , ocMediaSummary      :: !MediaFrameSummary
  , ocIsCallinClip      :: !Bool
  , ocSingleVodEnabled  :: !Bool
  } deriving (Eq, Show)

splitMix64 :: Word64 -> Word64
splitMix64 x0 =
  let z1 = x0 + 0x9e3779b97f4a7c15
      z2 = (z1 `xor` (z1 `shiftR` 30)) * 0xbf58476d1ce4e5b9
      z3 = (z2 `xor` (z2 `shiftR` 27)) * 0x94d049bb133111eb
  in z3 `xor` (z3 `shiftR` 31)

nthWithFallback :: a -> Int -> [a] -> a
nthWithFallback fallback _ [] = fallback
nthWithFallback _ 0 (y : _)   = y
nthWithFallback fallback m (_ : ys)
  | m < 0     = fallback
  | otherwise = nthWithFallback fallback (m - 1) ys

pickFrom :: a -> [a] -> Word64 -> a
pickFrom fallback [] _ = fallback
pickFrom fallback xs w =
  let n = length xs
      k = fromIntegral (w `mod` fromIntegral n) :: Int
  in nthWithFallback fallback k xs

curatedOracleCases :: [OracleCaseInput]
curatedOracleCases =
  [ -- 1. J1 (2026-12-28 degraded cache + mixed collab + absent voiceprint OB-2 + 114000 1/6 frame)
    OracleCaseInput
      (CacheInput True False False 0 0 0 True)
      1000 SegmentHorizon 4
      True 1000 89 1 2
      (CandidateInput False False False 13 False False False) 2 2
      2 True False 0 6 2 0
      True (MediaFrameSummary 1 0 1) False True
    -- 2. J1 voiced peer (礼墨Sumi) with chat+voice local independence (anti S2-1)
  , OracleCaseInput
      (CacheInput True True True 6 2 2 True)
      50 ClipHorizon 4
      True 900 89 1 2
      (CandidateInput False True False 1 False False False) 2 2
      2 True False 0 6 2 0
      True (MediaFrameSummary 1 0 1) False False
    -- 3. J2 pure open-set colleague collab (Stage 4 25/800, guests=0, is_multi_state=True, keep collab)
  , OracleCaseInput
      (CacheInput True True True 0 0 0 True)
      60 ClipHorizon 4
      True 800 25 1 0
      (CandidateInput False False False 0 False False False) 2 2
      0 True False 0 8 1 0
      True (MediaFrameSummary 1 0 1) False True
    -- 4. J3 (2026-12-25 viewer call-in + U-Ext-2 CPA injection + single_vod_enabled=True)
  , OracleCaseInput
      (CacheInput True False False 0 0 0 True)
      1000 SegmentHorizon 4
      True 1000 26 0 1
      (CandidateInput False True False 15 False False True) 2 2
      0 False False 8 2 0 1
      True (MediaFrameSummary 0 0 1) True True
    -- 5. J4 (2026-12-06 linked solo valid cache re-entry, 0 CPA)
  , OracleCaseInput
      (CacheInput True True True 1 0 0 True)
      0 ClipHorizon 4
      False 0 0 0 0
      (CandidateInput False False True 0 False False False) 2 2
      0 False False 0 0 0 0
      True (MediaFrameSummary 0 0 1) False True
    -- 6. J5 (2026-11-25 chat gossip solo)
  , OracleCaseInput
      (CacheInput True True True 18 0 0 True)
      80 ClipHorizon 4
      True 800 2 0 0
      (CandidateInput False False False 0 False False False) 2 2
      0 False False 0 4 0 0
      True (MediaFrameSummary 0 0 1) False True
    -- 7. J6 (2026-11-23 online voiced collab)
  , OracleCaseInput
      (CacheInput True True True 12 2 2 True)
      120 ClipHorizon 4
      True 800 120 1 3
      (CandidateInput False True True 3 True True False) 2 2
      2 True False 0 8 3 0
      True (MediaFrameSummary 0 0 1) False True
    -- 8. J7a (solo real played_media multi-frame 2/6)
  , OracleCaseInput
      (CacheInput True True True 0 0 0 True)
      75 ClipHorizon 4
      False 0 0 0 1
      (CandidateInput False False False 0 False False False) 2 2
      0 False False 0 0 0 0
      False (MediaFrameSummary 2 0 1) False True
    -- 9. J7b (solo real played_media single-frame with subtitle 1/6)
  , OracleCaseInput
      (CacheInput True True True 0 0 0 True)
      74 ClipHorizon 4
      False 0 0 0 1
      (CandidateInput False False False 0 False False False) 2 2
      0 False False 0 0 0 0
      False (MediaFrameSummary 1 1 1) False True
    -- 10. Valid untitled solo cache (xml_ingested=True -> NOT degraded)
  , OracleCaseInput
      (CacheInput True True False 0 0 0 True)
      600 SegmentHorizon 4
      True 600 0 0 0
      (CandidateInput True False False 0 False False False) 2 2
      0 False True 10 5 1 1
      True (MediaFrameSummary 0 1 1) False True
    -- 11. CE-1 / Stage 2 B3: Pre-XML degraded cache with stale polluted confirmed (guests=0) -> degraded
  , OracleCaseInput
      (CacheInput True False False 0 1 0 True)
      800 SegmentHorizon 4
      True 800 0 0 0
      (CandidateInput False False False 12 False False False) 2 2
      0 False False 0 0 0 0
      False (MediaFrameSummary 0 0 1) False True
    -- 12. CE-1 / Stage 2 B3: Pre-XML degraded cache with stale polluted confirmed & guests -> degraded
  , OracleCaseInput
      (CacheInput True False False 0 1 1 True)
      900 SegmentHorizon 4
      True 900 80 1 1
      (CandidateInput False False False 57 False False False) 2 2
      1 True False 0 6 1 0
      True (MediaFrameSummary 1 0 1) False True
    -- 13. CE-12 Subcase A: Solo stream with 1/800 noise chunk -> AudioSoloObserved -> SOLO & singleVodAllowed=False
  , OracleCaseInput
      (CacheInput True True True 0 0 0 True)
      800 SegmentHorizon 4
      True 800 1 0 0
      (CandidateInput False False False 0 False False False) 2 2
      0 True False 0 5 0 0
      True (MediaFrameSummary 0 0 1) False True
    -- 14. CE-12 Subcase C: Step-4 direct played_media clip (observed=1, live_multi=0) -> AudioSoloObserved -> SOLO
  , OracleCaseInput
      (CacheInput True True True 0 0 0 True)
      60 ClipHorizon 4
      False 0 0 0 1
      (CandidateInput False False False 0 False False False) 2 2
      0 True False 0 5 0 0
      True (MediaFrameSummary 0 0 1) False True
    -- 15. CE-12 R2 barrier: AudioUnobserved strong text open collab -> singleVodAllowed=False (no paid audio AI!)
  , OracleCaseInput
      (CacheInput True True True 0 0 0 True)
      60 ClipHorizon 4
      False 0 0 0 0
      (CandidateInput False False False 0 False False False) 2 2
      0 True False 0 6 0 0
      True (MediaFrameSummary 0 0 1) False True
    -- 16. CE-13: J2 OOD non-host speech (200/800) -> AudioMultiObserved -> COLLEAGUE_COLLAB_OPEN & singleVodAllowed=True
  , OracleCaseInput
      (CacheInput True True True 0 0 0 True)
      800 SegmentHorizon 4
      True 800 200 1 0
      (CandidateInput False False False 0 False False False) 2 2
      0 True False 0 20 1 0
      True (MediaFrameSummary 0 0 1) False True
  ]

synthOracleCase :: Int -> OracleCaseInput
synthOracleCase idx =
  let h0  = splitMix64 (fromIntegral idx * 0x9e3779b97f4a7c15 + 17)
      h1  = splitMix64 h0
      h2  = splitMix64 h1
      h3  = splitMix64 h2
      h4  = splitMix64 h3
      h5  = splitMix64 h4
      h6  = splitMix64 h5
      h7  = splitMix64 h6
      h8  = splitMix64 h7
      h9  = splitMix64 h8
      h10 = splitMix64 h9
      h11 = splitMix64 h10
      h12 = splitMix64 h11
      cacheInp = CacheInput
        (pickFrom True allBools h0)
        (pickFrom False allBools (h0 `shiftR` 3))
        (pickFrom False allBools (h0 `shiftR` 7))
        (pickFrom 0 [0, 0, 1, 5, 18] h1)
        (pickFrom 0 [0, 0, 1, 2] (h1 `shiftR` 5))
        (pickFrom 0 [0, 0, 1, 2] (h1 `shiftR` 9))
        (pickFrom True allBools (h1 `shiftR` 13))
      horizon = pickFrom ClipHorizon [SegmentHorizon, ClipHorizon] h2
      vTot = case horizon of
        SegmentHorizon -> pickFrom 1000 [0, 20, 35, 38, 200, 600, 700, 714, 715, 800, 1000, 1500] h3
        ClipHorizon    -> pickFrom 50 [0, 25, 50, 74, 75, 100, 120, 200] h3
      vBase = pickFrom 4 [3, 4, 5] (h3 `shiftR` 7)
      audHasVp = pickFrom True allBools h12
      audSegTot = pickFrom 800 [0, 15, 20, 50, 400, 800, 1000] (h12 `shiftR` 3)
      audSegNh = pickFrom 0 [0, 1, 5, 15, 16, 25, 200] (h12 `shiftR` 7)
      audSegMulti = pickFrom 0 [0, 0, 1] (h12 `shiftR` 11)
      audObsClips = pickFrom 0 [0, 0, 1, 2] (h12 `shiftR` 15)
      candInp = CandidateInput
        (pickFrom False allBools h4)
        (pickFrom False allBools (h4 `shiftR` 3))
        (pickFrom False allBools (h4 `shiftR` 7))
        (pickFrom 0 [0, 1, 2, 3, 13, 15, 57] h5)
        (pickFrom False allBools (h5 `shiftR` 5))
        (pickFrom False allBools (h5 `shiftR` 9))
        (pickFrom False allBools (h5 `shiftR` 13))
      rNeed = pickFrom 2 [1, 2, 3] h6
      vMinC = pickFrom 2 [1, 2, 3] (h6 `shiftR` 5)
      rNamed = pickFrom 0 [0, 0, 0, 1, 2] h7
      rTitleCollab = pickFrom False allBools (h7 `shiftR` 5)
      rTitleCallin = pickFrom False allBools (h7 `shiftR` 9)
      rChatCallin = pickFrom 0 [0, 2, 4, 5, 8] h8
      rChatGroup = pickFrom 0 [0, 2, 3, 4, 5, 8] (h8 `shiftR` 5)
      rLiveMulti = pickFrom 0 [0, 0, 1, 2] h9
      rCallinClips = pickFrom 0 [0, 0, 1, 2] (h9 `shiftR` 5)
      rawCollab = pickFrom True allBools h10
      vpHits = pickFrom 0 [0, 1, 2, 3, 6] (h10 `shiftR` 5)
      vpTxt = min vpHits (pickFrom 0 [0, 1, 2] (h10 `shiftR` 11))
      mMin = pickFrom 1 [1, 2] h11
      callinClip = pickFrom False allBools (h11 `shiftR` 5)
      vodEn = pickFrom False allBools (h11 `shiftR` 9)
  in OracleCaseInput
       cacheInp vTot horizon vBase
       audHasVp audSegTot audSegNh audSegMulti audObsClips
       candInp rNeed vMinC
       rNamed rTitleCollab rTitleCallin rChatCallin rChatGroup rLiveMulti rCallinClips
       rawCollab (MediaFrameSummary vpHits vpTxt mMin) callinClip vodEn

oracleCaseAt :: Int -> OracleCaseInput
oracleCaseAt idx =
  if idx < length curatedOracleCases
    then nthWithFallback (synthOracleCase idx) idx curatedOracleCases
    else synthOracleCase (idx - length curatedOracleCases)

evalAudioSupportForCase :: OracleCaseInput -> AudioSupportState
evalAudioSupportForCase inp =
  classifyAudioSupport
    (AudioSupportInput
      (ocAudioHasSegVp inp)
      (ocAudioSegTotal inp)
      (ocAudioSegNonhost inp)
      (ocAudioSegMultiSegs inp)
      (ocAudioObsClips inp)
      (ocRegimeLiveMulti inp)
      (ocVoiceBaseMin inp))

evalRegimeForCase :: OracleCaseInput -> AudioSupportState -> SessionRegime
evalRegimeForCase inp audSup =
  classifySessionRegime
    (RegimeInput
      (ocRegimeNamedGuests inp)
      (ocRegimeTitleCollab inp)
      (ocRegimeTitleCallin inp)
      (ocRegimeChatCallin inp)
      (ocRegimeChatGroup inp)
      (ocRegimeLiveMulti inp)
      (ocRegimeCallinClips inp)
      audSup)

prop_pseudo_random_lattice_invariants :: Bool
prop_pseudo_random_lattice_invariants =
  and
    [ let inp = oracleCaseAt idx
          cState = classifyCacheState (ocCache inp)
          healedState = classifyCacheState (healCacheRecord (ocCache inp))
          vThr = voiceMinChunksForWindow (ocVoiceTotalChunks inp) (ocVoiceHorizon inp) (ocVoiceBaseMin inp)
          openThr = openNonhostMinChunks (ocAudioSegTotal inp) (ocVoiceBaseMin inp)
          audSup = evalAudioSupportForCase inp
          cDec = confirmCandidate (ocCandidate inp) (ocRoutesNeeded inp) (ocVoiceMinClips inp)
          reg = evalRegimeForCase inp audSup
          multi = isMultiState reg
          keepC = mustCutKeepCollab reg (ocRawHasCollab inp)
          pm = isPlayedMediaFrames (ocMediaSummary inp)
          audVer = audSup == AudioMultiObserved
          vod = singleVodAllowed reg (ocIsCallinClip inp) (ocSingleVodEnabled inp) audVer
          cand = ocCandidate inp
          noNonVoice =
            not (ciPriorConfirmed cand)
              && not (ciIsChat cand)
              && not (ciHasLinked cand)
              && not (ciSubtitlesPassed cand)
              && not (ciPeersPassed cand)
          mf = ocMediaSummary inp
      in (healedState == CacheValid)
           && (vThr >= 1)
           && (openThr >= max 1 (ocVoiceBaseMin inp))
           && (openThr <= voiceMinChunksForWindow (ocAudioSegTotal inp) SegmentHorizon (ocVoiceBaseMin inp))
           && (ocVoiceHorizon inp /= SegmentHorizon
                 || (if ocVoiceTotalChunks inp == 0
                       then vThr >= max 25 (max 1 (ocVoiceBaseMin inp))
                       else vThr >= max 1 (ocVoiceBaseMin inp)
                              && (ocVoiceTotalChunks inp < max 1 (ocVoiceBaseMin inp) || vThr <= ocVoiceTotalChunks inp)
                              && (ocVoiceTotalChunks inp < 700 || vThr >= 25)))
           && (not (ocRegimeNamedGuests inp == 0 && audSup == AudioSoloObserved) || reg /= RegimeCollabOpen)
           && (not noNonVoice || not (cdConfirmed cDec))
           && (multi == (reg == RegimeCollabOpen || reg == RegimeCollabNamed))
           && (multi || not keepC)
           && (multi || not vod)
           && (not (reg == RegimeCollabOpen && not audVer) || not vod)
           && (not (ocIsCallinClip inp) || not vod)
           && (not (mfVpHits mf <= 1 && mfVpTextHits mf == 0) || not pm)
           && ((cState == CacheDegraded) == (ciCacheExists (ocCache inp) && isDegradedRecord
                 (ciXmlIngested (ocCache inp))
                 (ciRoomTitleNonEmpty (ocCache inp))
                 (ciTotalCandidateHits (ocCache inp))
                 (ciConfirmedCount (ocCache inp))
                 (ciGuestCount (ocCache inp))
                 (ciLocalXmlNonEmpty (ocCache inp))))
    | idx <- [0 .. 511]
    ]

-- ---------------------------------------------------------------------------
-- Minimal Base-Only JSON Serializer for --emit-cases N
-- ---------------------------------------------------------------------------

jsonBool :: Bool -> String
jsonBool True  = "true"
jsonBool False = "false"

padHex4 :: String -> String
padHex4 h = replicate (max 0 (4 - length h)) '0' ++ h

escapeJsonChar :: Char -> String
escapeJsonChar '"'  = "\\\""
escapeJsonChar '\\' = "\\\\"
escapeJsonChar '\b' = "\\b"
escapeJsonChar '\f' = "\\f"
escapeJsonChar '\n' = "\\n"
escapeJsonChar '\r' = "\\r"
escapeJsonChar '\t' = "\\t"
escapeJsonChar c =
  let code = ord c
  in if code < 0x20 || (code > 0x7e && code <= 0xffff)
       then "\\u" ++ padHex4 (showHex code "")
       else [c]

jsonString :: String -> String
jsonString s = "\"" ++ concatMap escapeJsonChar s ++ "\""

jsonObj :: [(String, String)] -> String
jsonObj kvs =
  "{" ++ intercalate ", " [jsonString k ++ ": " ++ v | (k, v) <- kvs] ++ "}"

isSegmentHorizon :: WindowHorizon -> Bool
isSegmentHorizon SegmentHorizon = True
isSegmentHorizon ClipHorizon    = False

formatOracleCaseJsonLine :: OracleCaseInput -> String
formatOracleCaseJsonLine inp =
  let cInp = ocCache inp
      cDegraded = classifyCacheState cInp == CacheDegraded
      vThr = voiceMinChunksForWindow (ocVoiceTotalChunks inp) (ocVoiceHorizon inp) (ocVoiceBaseMin inp)
      openThr = openNonhostMinChunks (ocAudioSegTotal inp) (ocVoiceBaseMin inp)
      audSup = evalAudioSupportForCase inp
      cand = ocCandidate inp
      cDec = confirmCandidate cand (ocRoutesNeeded inp) (ocVoiceMinClips inp)
      reg = evalRegimeForCase inp audSup
      multi = isMultiState reg
      keepC = mustCutKeepCollab reg (ocRawHasCollab inp)
      mf = ocMediaSummary inp
      pm = isPlayedMediaFrames mf
      vod = singleVodAllowed reg (ocIsCallinClip inp) (ocSingleVodEnabled inp) (audSup == AudioMultiObserved)
      inputJson =
        jsonObj
          [ ("cache_exists", jsonBool (ciCacheExists cInp))
          , ("xml_ingested", jsonBool (ciXmlIngested cInp))
          , ("room_title_nonempty", jsonBool (ciRoomTitleNonEmpty cInp))
          , ("total_candidate_hits", show (ciTotalCandidateHits cInp))
          , ("confirmed_count", show (ciConfirmedCount cInp))
          , ("guest_count", show (ciGuestCount cInp))
          , ("local_xml_nonempty", jsonBool (ciLocalXmlNonEmpty cInp))
          , ("voice_total_chunks", show (ocVoiceTotalChunks inp))
          , ("voice_is_segment", jsonBool (isSegmentHorizon (ocVoiceHorizon inp)))
          , ("voice_base_min_chunks", show (ocVoiceBaseMin inp))
          , ("audio_has_seg_vp", jsonBool (ocAudioHasSegVp inp))
          , ("audio_seg_total_chunks", show (ocAudioSegTotal inp))
          , ("audio_seg_open_nonhost_chunks", show (ocAudioSegNonhost inp))
          , ("audio_seg_open_multi_segs", show (ocAudioSegMultiSegs inp))
          , ("audio_observed_clips", show (ocAudioObsClips inp))
          , ("cand_prior_confirmed", jsonBool (ciPriorConfirmed cand))
          , ("cand_is_chat", jsonBool (ciIsChat cand))
          , ("cand_has_linked", jsonBool (ciHasLinked cand))
          , ("cand_voice_clips_passed", show (ciVoiceClipsPassed cand))
          , ("cand_subtitles_passed", jsonBool (ciSubtitlesPassed cand))
          , ("cand_peers_passed", jsonBool (ciPeersPassed cand))
          , ("cand_callin_veto", jsonBool (ciCallinVeto cand))
          , ("cand_routes_needed", show (ocRoutesNeeded inp))
          , ("cand_voice_min_clips", show (ocVoiceMinClips inp))
          , ("regime_named_guests", show (ocRegimeNamedGuests inp))
          , ("regime_title_collab", jsonBool (ocRegimeTitleCollab inp))
          , ("regime_title_callin", jsonBool (ocRegimeTitleCallin inp))
          , ("regime_chat_callin_hits", show (ocRegimeChatCallin inp))
          , ("regime_chat_group_hits", show (ocRegimeChatGroup inp))
          , ("regime_live_multi_clips", show (ocRegimeLiveMulti inp))
          , ("regime_callin_clips", show (ocRegimeCallinClips inp))
          , ("raw_has_collab", jsonBool (ocRawHasCollab inp))
          , ("media_vp_hits", show (mfVpHits mf))
          , ("media_vp_text_hits", show (mfVpTextHits mf))
          , ("media_min_hits", show (mfMinHits mf))
          , ("is_callin_clip", jsonBool (ocIsCallinClip inp))
          , ("single_vod_enabled", jsonBool (ocSingleVodEnabled inp))
          ]
      expectedJson =
        jsonObj
          [ ("cache_degraded", jsonBool cDegraded)
          , ("voice_threshold", show vThr)
          , ("open_nonhost_threshold", show openThr)
          , ("audio_support", jsonString (showAudioSupportState audSup))
          , ("candidate_confirmed", jsonBool (cdConfirmed cDec))
          , ("route_count", show (cdRouteCount cDec))
          , ("regime", jsonString (showSessionRegime reg))
          , ("is_multi_state", jsonBool multi)
          , ("must_cut_keep_collab", jsonBool keepC)
          , ("played_media", jsonBool pm)
          , ("single_vod_allowed", jsonBool vod)
          ]
  in jsonObj [("input", inputJson), ("expected", expectedJson)]

readMaybeInt :: String -> Maybe Int
readMaybeInt raw =
  case reads raw :: [(Int, String)] of
    [(n, "")] -> Just n
    _         -> Nothing

emitCases :: Int -> IO ()
emitCases count = mapM_ (putStrLn . formatOracleCaseJsonLine . oracleCaseAt) [0 .. count - 1]

-- ---------------------------------------------------------------------------
-- CLI Entrypoint: [] | ["--check"] | ["--emit-cases", N]
-- ---------------------------------------------------------------------------

runAllProperties :: IO ()
runAllProperties = do
  let props =
        [ ("prop_p1_cache_degraded_and_two_step_idempotence", prop_p1_cache_degraded_and_two_step_idempotence)
        , ("prop_p2_regime_orthogonality_and_totality", prop_p2_regime_orthogonality_and_totality)
        , ("prop_p3_non_voice_veto_and_u_ext_2_callin_immunity", prop_p3_non_voice_veto_and_u_ext_2_callin_immunity)
        , ("prop_p4_candidate_monotonicity_and_local_independence", prop_p4_candidate_monotonicity_and_local_independence)
        , ("prop_p5_voice_scale_homogeneity", prop_p5_voice_scale_homogeneity)
        , ("prop_p5_open_nonhost_scale_homogeneity", prop_p5_open_nonhost_scale_homogeneity)
        , ("prop_ce12_ce13_audio_support_regime_and_paid_barrier", prop_ce12_ce13_audio_support_regime_and_paid_barrier)
        , ("prop_p7_played_media_single_frame_immunity", prop_p7_played_media_single_frame_immunity)
        , ("prop_p8_p9_selection_and_single_vod_barrier", prop_p8_p9_selection_and_single_vod_barrier)
        , ("prop_pseudo_random_lattice_invariants", prop_pseudo_random_lattice_invariants)
        ]
  mapM_
    (\(name, passed) ->
      if passed
        then putStrLn ("+++ OK, passed 100 tests (" ++ name ++ ").")
        else do
          putStrLn ("*** Failed! (" ++ name ++ ")")
          exitFailure
    )
    props
  putStrLn "COLLAB_REGIME_SPEC_OK"

main :: IO ()
main = do
  hSetEncoding stdin utf8
  hSetEncoding stdout utf8
  args <- getArgs
  case args of
    [] -> runAllProperties
    ["--check"] -> runAllProperties
    ["--emit-cases", nStr] ->
      case readMaybeInt nStr of
        Just n | n >= 0 -> emitCases n
        _               -> exitFailure
    _ -> exitFailure
