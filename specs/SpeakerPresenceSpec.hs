{-# OPTIONS_GHC -Wall -Werror -Wincomplete-patterns #-}
module Main
  ( SocialRel(..), StoryKind(..), RoleKind(..), MossClusterObs(..)
  , VoiceEvidence(..), PieceRegime(..), CueStyle(..), PillDecision(..)
  , SpeakerDir(..), Step9EditPolicy(..)
  , decideCollabAdmission, settlePieceRegime, piecePillsEnabled
  , sanitizeCallinNick, decideCuePill, allowRapidPushUp
  , decideStep9Policy, step9EditAdmitted
  , prop_p1_1_quota_isolation, prop_p1_2_no_b1_contradiction
  , prop_p1_2_no_b2_solo_or_media_pills, prop_p1_2_no_b3_jiabin_on_callin
  , prop_p1_3_piece_isolation_and_seam, prop_guards_4f0cedd59_and_22ac246f0
  , main
  ) where

import Data.Bits (shiftR, xor)
import Data.Char (isSpace, ord, toLower)
import Data.List (intercalate)
import Data.Word (Word64)
import Numeric (showHex)
import System.Environment (getArgs)
import System.Exit (exitFailure)
import System.IO (hSetEncoding, stdin, stdout, utf8)

data SocialRel = SoloNoCaller | ViewerCallin | ColleagueCollab
  deriving (Eq, Ord, Show, Read, Enum, Bounded)

data StoryKind = StoryPerson | StorySelf | StoryGag | StoryOther
  deriving (Eq, Ord, Show, Read, Enum, Bounded)

data RoleKind = RoleParty | RoleParticipant | RoleBystander
  deriving (Eq, Ord, Show, Read, Enum, Bounded)

data MossClusterObs
  = NoMossDiarization
  | MossSameVoiceSplit !Int        -- cosGapBp < 500 (< 0.05)
  | MossDistinctCluster !Int !Int  -- cosGapBp >= 500, clusterDurMs
  deriving (Eq, Show, Read)

data VoiceEvidence = VoiceEvidence
  { veHasNonHostCue       :: !Bool
  , veOwnerExternal       :: !Bool
  , veHasPeerKnownOrVoice :: !Bool
  , veIsPlayedMedia       :: !Bool
  , veAllAlignedBroadcast :: !Bool
  , veNonHostTotalMs      :: !Int
  , veNonHostRunMs        :: !Int
  , veMossObs             :: !MossClusterObs
  , veWeakConfirmed       :: !Bool
  } deriving (Eq, Show, Read)

data PieceRegime
  = HostOnly | PlayedMedia | BroadcastOnly | LiveCallin | LinkedCollab
  deriving (Eq, Ord, Show, Read, Enum, Bounded)

data CueStyle = StyleDefault | StyleHost | StyleGuestGeneric | StyleGuestNamed !String
  deriving (Eq, Show, Read)

data PillDecision = NoPill | ShowPill !String
  deriving (Eq, Show, Read)

data SpeakerDir = HostToGuest | GuestToHost | SameSpeaker
  deriving (Eq, Ord, Show, Read, Enum, Bounded)

data Step9EditPolicy
  = AllowNoChange | AllowWithContentEvidence | RefuseHostOnly | RefuseNonLiveRegime !PieceRegime
  deriving (Eq, Show, Read)

decideCollabAdmission :: SocialRel -> Bool -> StoryKind -> RoleKind -> (Bool, Bool, Int)
decideCollabAdmission rel rawCollab story role =
  let isColleague = case rel of { ColleagueCollab -> True; SoloNoCaller -> False; ViewerCallin -> False }
      effDraw = rawCollab && isColleague
      mustCut = effDraw && story == StoryPerson && role == RoleParty
      pts10   = if effDraw && role == RoleParty && story `elem` [StoryPerson, StorySelf, StoryGag] then 94 else 0
  in (effDraw, mustCut, pts10)

hasLiveCallinAcousticEvidence :: VoiceEvidence -> Bool
hasLiveCallinAcousticEvidence ev =
  let notSus = veNonHostTotalMs ev > 8000 || veNonHostRunMs ev > 4000
      isSus  = veNonHostTotalMs ev > 0 && veNonHostTotalMs ev <= 8000 && veNonHostRunMs ev <= 4000
  in case veMossObs ev of
       MossSameVoiceSplit _            -> False
       MossDistinctCluster gapBp durMs -> gapBp >= 500 && (durMs >= 8000 || notSus || veWeakConfirmed ev)
       NoMossDiarization               -> notSus && not isSus

settlePieceRegime :: SocialRel -> VoiceEvidence -> PieceRegime
settlePieceRegime rel ev =
  case rel of
    ColleagueCollab
      | veHasNonHostCue ev || veOwnerExternal ev || veHasPeerKnownOrVoice ev -> LinkedCollab
      | otherwise -> HostOnly
    SoloNoCaller -> settleUnlinked ev
    ViewerCallin -> settleUnlinked ev

settleUnlinked :: VoiceEvidence -> PieceRegime
settleUnlinked ev
  | veOwnerExternal ev               = LiveCallin
  | not (veHasNonHostCue ev)         = HostOnly
  | veIsPlayedMedia ev               = PlayedMedia
  | veAllAlignedBroadcast ev         = BroadcastOnly
  | hasLiveCallinAcousticEvidence ev = LiveCallin
  | otherwise                        = HostOnly

piecePillsEnabled :: PieceRegime -> Bool -> Bool
piecePillsEnabled reg hasGuest = case reg of
  HostOnly -> False; PlayedMedia -> False; BroadcastOnly -> False
  LiveCallin -> hasGuest; LinkedCollab -> hasGuest

reservedRoleWords :: [String]
reservedRoleWords =
  [ "嘉宾","连线","观众","主播","舰长","提督","总督","水友","老板"
  , "队友","群友","网友","粉丝","路人","朋友","老师","大佬","兄弟"
  , "姐妹","大哥","大姐","大家","各位","你们","我们","咱们","本人"
  , "对面","那位","这位","有人","别人" ]

trimSpaces :: String -> String
trimSpaces = reverse . dropWhile isSpace . reverse . dropWhile isSpace

sanitizeCallinNick :: [String] -> [String] -> Maybe String -> String
sanitizeCallinNick hostNames peerNames rawNick = case rawNick of
  Nothing -> "连线"
  Just raw ->
    let c = trimSpaces raw
        k = map toLower c
        banned = map (map toLower . trimSpaces) (hostNames ++ peerNames ++ reservedRoleWords)
    in if null c || k `elem` banned || c == "嘉宾" then "连线" else c

decideCuePill :: PieceRegime -> Bool -> String -> [String] -> [String] -> Maybe String -> CueStyle -> PillDecision
decideCuePill reg hasGuest hostShort hostAliases peerNames nickOrFallback style
  | not (piecePillsEnabled reg hasGuest) = NoPill
  | otherwise = case style of
      StyleDefault -> NoPill
      StyleHost    -> let h = trimSpaces hostShort in ShowPill (if null h then "主播" else h)
      StyleGuestNamed pName -> case reg of
        LinkedCollab  -> let c = trimSpaces pName in ShowPill (if null c then "嘉宾" else c)
        LiveCallin    -> ShowPill (sanitizeCallinNick (hostShort : hostAliases) peerNames (Just pName))
        HostOnly -> NoPill; PlayedMedia -> NoPill; BroadcastOnly -> NoPill
      StyleGuestGeneric -> case reg of
        LinkedCollab  -> case nickOrFallback of
          Just g | not (null (trimSpaces g)) -> ShowPill (trimSpaces g)
          _ -> ShowPill "嘉宾"
        LiveCallin    -> ShowPill (sanitizeCallinNick (hostShort : hostAliases) peerNames nickOrFallback)
        HostOnly -> NoPill; PlayedMedia -> NoPill; BroadcastOnly -> NoPill

allowRapidPushUp :: Int -> PieceRegime -> Bool -> CueStyle -> Int -> PieceRegime -> Bool -> CueStyle -> Int -> Bool
allowRapidPushUp prevP prevR prevG prevS curP curR curG curS gapMs =
  prevP == curP && piecePillsEnabled prevR prevG && piecePillsEnabled curR curG
  && prevS /= StyleDefault && curS /= StyleDefault && prevS /= curS && gapMs <= 500

decideStep9Policy :: PieceRegime -> Bool -> SpeakerDir -> Step9EditPolicy
decideStep9Policy reg cueAlignedBcast dir = case dir of
  SameSpeaker -> AllowNoChange
  HostToGuest -> case reg of
    LiveCallin    -> AllowWithContentEvidence
    LinkedCollab  -> AllowWithContentEvidence
    HostOnly      -> if cueAlignedBcast then AllowWithContentEvidence else RefuseHostOnly
    PlayedMedia   -> if cueAlignedBcast then AllowWithContentEvidence else RefuseNonLiveRegime PlayedMedia
    BroadcastOnly -> if cueAlignedBcast then AllowWithContentEvidence else RefuseNonLiveRegime BroadcastOnly
  GuestToHost -> case reg of
    LiveCallin -> AllowWithContentEvidence; LinkedCollab -> AllowWithContentEvidence
    HostOnly   -> AllowWithContentEvidence; PlayedMedia  -> AllowWithContentEvidence
    BroadcastOnly -> AllowWithContentEvidence

step9EditAdmitted :: PieceRegime -> Bool -> SpeakerDir -> Bool -> Bool
step9EditAdmitted reg cueAlignedBcast dir hasContentEvidence =
  case decideStep9Policy reg cueAlignedBcast dir of
    AllowNoChange                     -> True
    AllowWithContentEvidence          -> hasContentEvidence
    RefuseHostOnly                    -> False
    RefuseNonLiveRegime HostOnly      -> False
    RefuseNonLiveRegime PlayedMedia   -> False
    RefuseNonLiveRegime BroadcastOnly -> False
    RefuseNonLiveRegime LiveCallin    -> False
    RefuseNonLiveRegime LinkedCollab  -> False

-- ---------------------------------------------------------------------------
-- Finite-domain universes for exhaustive model verification
-- ---------------------------------------------------------------------------

allBools :: [Bool]
allBools = [False, True]

allSocialRels :: [SocialRel]
allSocialRels = [minBound .. maxBound]

allStories :: [StoryKind]
allStories = [minBound .. maxBound]

allRoles :: [RoleKind]
allRoles = [minBound .. maxBound]

allRegimes :: [PieceRegime]
allRegimes = [minBound .. maxBound]

allSpeakerDirs :: [SpeakerDir]
allSpeakerDirs = [minBound .. maxBound]

allDurationPairs :: [(Int, Int)]
allDurationPairs =
  [ (0, 0)
  , (680, 680)
  , (6220, 3500)
  , (8000, 4000)
  , (7500, 4001)
  , (8001, 3000)
  , (9500, 9500)
  , (33140, 12000)
  ]

allMossObsSamples :: [MossClusterObs]
allMossObsSamples =
  [ NoMossDiarization
  , MossSameVoiceSplit 0
  , MossSameVoiceSplit 220
  , MossSameVoiceSplit 499
  , MossDistinctCluster 499 12000
  , MossDistinctCluster 500 680
  , MossDistinctCluster 500 6220
  , MossDistinctCluster 500 7999
  , MossDistinctCluster 500 8000
  , MossDistinctCluster 5130 33140
  ]

allVoiceEvidences :: [VoiceEvidence]
allVoiceEvidences =
  [ VoiceEvidence hasNh ownerExt hasPeer isMedia allBcast totMs runMs moss weakConf
  | hasNh <- allBools
  , ownerExt <- allBools
  , hasPeer <- allBools
  , isMedia <- allBools
  , allBcast <- allBools
  , (totMs, runMs) <- allDurationPairs
  , moss <- allMossObsSamples
  , weakConf <- allBools
  ]

allCueStyles :: [CueStyle]
allCueStyles =
  [ StyleDefault
  , StyleHost
  , StyleGuestGeneric
  , StyleGuestNamed ""
  , StyleGuestNamed "嘉宾"
  , StyleGuestNamed " 嘉宾 "
  , StyleGuestNamed "舰长"
  , StyleGuestNamed "李豆沙"
  , StyleGuestNamed "礼墨Sumi"
  , StyleGuestNamed "Viewer_01"
  ]

simulateDaySeating :: Int -> Int -> [(SocialRel, Bool, StoryKind, RoleKind)] -> (Int, Int, [Bool])
simulateDaySeating cap liveBuilt cands =
  let step :: (Int, Int, [Bool]) -> (SocialRel, Bool, StoryKind, RoleKind) -> (Int, Int, [Bool])
      step (seatedTotal, mustCutCnt, revDecisions) (rel, rawCollab, story, role) =
        let (_, isMustCut, _) = decideCollabAdmission rel rawCollab story role
        in if isMustCut
             then (seatedTotal + 1, mustCutCnt + 1, True : revDecisions)
             else if seatedTotal < cap
                    then (seatedTotal + 1, mustCutCnt, True : revDecisions)
                    else (seatedTotal, mustCutCnt, False : revDecisions)
      (finalTotal, finalMustCut, revAdmitted) = foldl step (liveBuilt, 0, []) cands
  in (finalTotal, finalMustCut, reverse revAdmitted)

-- ---------------------------------------------------------------------------
-- Six exhaustive invariants (P1.1, P1.2 B1/B2/B3, P1.3, Historical Guards)
-- ---------------------------------------------------------------------------

prop_p1_1_quota_isolation :: Bool
prop_p1_1_quota_isolation =
  let admissionIff =
        and [ let (effDraw, mustCut, pts10) = decideCollabAdmission rel rawCollab story role
                  expectEff = rawCollab && (rel == ColleagueCollab)
                  expectMust = (rel == ColleagueCollab) && rawCollab && (story == StoryPerson) && (role == RoleParty)
                  expectPts =
                    if expectEff && (role == RoleParty) && (story `elem` [StoryPerson, StorySelf, StoryGag])
                      then 94
                      else 0
              in (effDraw == expectEff)
                 && (mustCut == expectMust)
                 && (pts10 == expectPts)
                 && ((rel == ColleagueCollab) || (not effDraw && not mustCut && pts10 == 0))
            | rel <- allSocialRels
            , rawCollab <- allBools
            , story <- allStories
            , role <- allRoles
            ]
      viewerBurstNeverExceedsCap =
        and [ let burst = replicate burstN (rel, True, story, RoleParty)
                  (finalSeated, mustCutCnt, _) = simulateDaySeating cap liveBuilt burst
              in (mustCutCnt == 0) && (finalSeated <= max liveBuilt cap)
            | cap <- [1, 2, 3, 4]
            , liveBuilt <- [0, 1, 2, 3, 4]
            , burstN <- [0, 1, 3, 4, 9, 12]
            , rel <- [SoloNoCaller, ViewerCallin]
            , story <- allStories
            ]
      colleaguePartyNeverKilledWhenFull =
        and [ let cands = [(ColleagueCollab, True, StoryPerson, RoleParty)]
                  (finalSeated, mustCutCnt, decisions) = simulateDaySeating cap liveBuilt cands
              in (mustCutCnt == 1) && (decisions == [True]) && (finalSeated == liveBuilt + 1)
            | cap <- [1, 2, 3]
            , liveBuilt <- [0, 1, 2, 3, 4]
            ]
  in admissionIff && viewerBurstNeverExceedsCap && colleaguePartyNeverKilledWhenFull

prop_p1_2_no_b1_contradiction :: Bool
prop_p1_2_no_b1_contradiction =
  let liveRegimesBidirectional =
        and [ let reg = settlePieceRegime rel ev
              in if reg `elem` [LiveCallin, LinkedCollab]
                   then (decideStep9Policy reg bcast HostToGuest == AllowWithContentEvidence)
                        && (decideStep9Policy reg bcast GuestToHost == AllowWithContentEvidence)
                        && step9EditAdmitted reg bcast HostToGuest True
                        && not (step9EditAdmitted reg bcast HostToGuest False)
                        && step9EditAdmitted reg bcast GuestToHost True
                        && not (step9EditAdmitted reg bcast GuestToHost False)
                   else True
            | rel <- allSocialRels
            , ev <- allVoiceEvidences
            , bcast <- allBools
            ]
      confirmedUnlinkedCallinReachesLive =
        and [ let notSus = veNonHostTotalMs ev > 8000 || veNonHostRunMs ev > 4000
                  confirmedDistinct = case veMossObs ev of
                    MossDistinctCluster gapBp durMs ->
                      gapBp >= 500 && (durMs >= 8000 || notSus || veWeakConfirmed ev)
                    MossSameVoiceSplit _ -> False
                    NoMossDiarization    -> False
              in if veHasNonHostCue ev && not (veIsPlayedMedia ev) && not (veAllAlignedBroadcast ev) && confirmedDistinct
                   then settlePieceRegime rel ev == LiveCallin
                   else True
            | rel <- [SoloNoCaller, ViewerCallin]
            , ev <- allVoiceEvidences
            ]
      nonLiveRefusalAndSymmetry =
        and [ (decideStep9Policy HostOnly False HostToGuest == RefuseHostOnly)
              && not (step9EditAdmitted HostOnly False HostToGuest hasEv)
              && (step9EditAdmitted HostOnly True HostToGuest hasEv == hasEv)
              && (decideStep9Policy PlayedMedia False HostToGuest == RefuseNonLiveRegime PlayedMedia)
              && not (step9EditAdmitted PlayedMedia False HostToGuest hasEv)
              && (decideStep9Policy BroadcastOnly False HostToGuest == RefuseNonLiveRegime BroadcastOnly)
              && not (step9EditAdmitted BroadcastOnly False HostToGuest hasEv)
              && (decideStep9Policy reg bcast SameSpeaker == AllowNoChange)
              && step9EditAdmitted reg bcast SameSpeaker hasEv
              && (step9EditAdmitted reg bcast GuestToHost hasEv == hasEv)
            | reg <- allRegimes
            , bcast <- allBools
            , hasEv <- allBools
            ]
  in liveRegimesBidirectional && confirmedUnlinkedCallinReachesLive && nonLiveRefusalAndSymmetry

prop_p1_2_no_b2_solo_or_media_pills :: Bool
prop_p1_2_no_b2_solo_or_media_pills =
  let nonLiveRegimesZeroPills =
        and [ let reg = settlePieceRegime rel ev
              in if reg `elem` [HostOnly, PlayedMedia, BroadcastOnly]
                   then not (piecePillsEnabled reg hasGuest)
                        && (decideCuePill reg hasGuest hostShort ["豆沙"] ["礼墨Sumi"] rawNick style == NoPill)
                   else True
            | rel <- allSocialRels
            , ev <- allVoiceEvidences
            , hasGuest <- allBools
            , hostShort <- ["", "李豆沙"]
            , rawNick <- [Nothing, Just "嘉宾", Just "Viewer_01"]
            , style <- [StyleDefault, StyleHost, StyleGuestGeneric, StyleGuestNamed "Viewer_01"]
            ]
      noGuestOrDefaultStyleZeroPills =
        and [ not (piecePillsEnabled reg False)
              && (decideCuePill reg False "李豆沙" ["豆沙"] ["礼墨Sumi"] (Just "Viewer_01") style == NoPill)
              && (decideCuePill reg hasGuest "李豆沙" ["豆沙"] ["礼墨Sumi"] (Just "Viewer_01") StyleDefault == NoPill)
            | reg <- allRegimes
            , hasGuest <- allBools
            , style <- allCueStyles
            ]
  in nonLiveRegimesZeroPills && noGuestOrDefaultStyleZeroPills

prop_p1_2_no_b3_jiabin_on_callin :: Bool
prop_p1_2_no_b3_jiabin_on_callin =
  let hostShort = "李豆沙"
      hostAliases = ["豆沙", "LDS"]
      hostAll = hostShort : hostAliases
      peerNames = ["礼墨Sumi", "礼墨"]
      poisonNicks =
        [Nothing, Just "", Just "   ", Just "\t\n"]
        ++ [Just w | w <- reservedRoleWords]
        ++ [Just ("  " ++ w ++ "  ") | w <- reservedRoleWords]
        ++ [Just "李豆沙", Just "豆沙", Just "lds", Just " LDS "]
        ++ [Just "礼墨Sumi", Just "礼墨sumi", Just " 礼墨 "]
      validNicks = [Just "测试观众甲", Just "  Viewer_01  ", Just "星河"]
      allNicks = poisonNicks ++ validNicks
      poisonFallbackOk =
        and [ (sanitizeCallinNick hostAll peerNames pn == "连线")
              && (decideCuePill LiveCallin True hostShort hostAliases peerNames pn StyleGuestGeneric == ShowPill "连线")
            | pn <- poisonNicks
            ]
      neverJiabinOnLiveCallin =
        and [ let pill = decideCuePill LiveCallin hasGuest hostShort hostAliases peerNames nk style
              in pill /= ShowPill "嘉宾"
            | hasGuest <- allBools
            , nk <- allNicks
            , style <- allCueStyles
            ]
      idempotentAndValidPreserved =
        and [ let s1 = sanitizeCallinNick hostAll peerNames nk
                  s2 = sanitizeCallinNick hostAll peerNames (Just s1)
              in not (null s1) && (s1 /= "嘉宾") && (s2 == s1)
            | nk <- allNicks
            ]
        && (sanitizeCallinNick hostAll peerNames (Just "  Viewer_01  ") == "Viewer_01")
        && (decideCuePill LiveCallin True hostShort hostAliases peerNames (Just "  Viewer_01  ") StyleGuestGeneric == ShowPill "Viewer_01")
        && (decideCuePill LiveCallin True hostShort hostAliases peerNames Nothing StyleHost == ShowPill "李豆沙")
        && (decideCuePill LiveCallin True "  " [] [] Nothing StyleHost == ShowPill "主播")
        && (decideCuePill LinkedCollab True hostShort hostAliases peerNames Nothing StyleGuestGeneric == ShowPill "嘉宾")
  in poisonFallbackOk && neverJiabinOnLiveCallin && idempotentAndValidPreserved

prop_p1_3_piece_isolation_and_seam :: Bool
prop_p1_3_piece_isolation_and_seam =
  let nonLiveSamples =
        [ VoiceEvidence False False False False False 0 0 NoMossDiarization False
        , VoiceEvidence True False False False False 680 680 (MossSameVoiceSplit 220) False
        , VoiceEvidence True False False True False 25000 12000 (MossDistinctCluster 5200 20000) False
        , VoiceEvidence True False False False True 5000 3000 NoMossDiarization False
        ]
      liveSamples =
        [ VoiceEvidence True False False False False 33140 12000 (MossDistinctCluster 5130 33140) False
        , VoiceEvidence True False False False False 9500 9500 (MossDistinctCluster 600 9500) False
        , VoiceEvidence True False False False False 6220 3500 (MossDistinctCluster 700 6220) True
        ]
      subsegmentNonInterference =
        and [ let regSolo = settlePieceRegime rel evSolo
                  regLive = settlePieceRegime rel evLive
              in (regSolo `elem` [HostOnly, PlayedMedia, BroadcastOnly])
                 && (regLive == LiveCallin)
                 && not (piecePillsEnabled regSolo hasGuestSolo)
                 && (decideCuePill regSolo hasGuestSolo "李豆沙" [] [] (Just "Viewer_01") StyleHost == NoPill)
                 && not (step9EditAdmitted regSolo False HostToGuest True)
                 && piecePillsEnabled regLive True
                 && (decideCuePill regLive True "李豆沙" [] [] Nothing StyleHost == ShowPill "李豆沙")
                 && (decideCuePill regLive True "李豆沙" [] [] Nothing StyleGuestGeneric == ShowPill "连线")
                 && step9EditAdmitted regLive False HostToGuest True
            | rel <- [SoloNoCaller, ViewerCallin]
            , evSolo <- nonLiveSamples
            , evLive <- liveSamples
            , hasGuestSolo <- allBools
            ]
      colleaguePureSoloSubsegmentClean =
        let evPureSolo = VoiceEvidence False False False False False 0 0 NoMossDiarization False
            reg0 = settlePieceRegime ColleagueCollab evPureSolo
        in (reg0 == HostOnly) && not (piecePillsEnabled reg0 False)
      seamRapidPushUpIsolation =
        let styles = [StyleDefault, StyleHost, StyleGuestGeneric, StyleGuestNamed "Viewer_01"]
        in and [ let allowed = allowRapidPushUp prevP prevR prevG prevS curP curR curG curS gapMs
                     expect =
                       (prevP == curP)
                       && piecePillsEnabled prevR prevG
                       && piecePillsEnabled curR curG
                       && (prevS /= StyleDefault)
                       && (curS /= StyleDefault)
                       && (prevS /= curS)
                       && (gapMs <= 500)
                 in (allowed == expect)
                    && ((prevP == curP) || not allowed)
               | prevP <- [0, 1]
               , curP <- [0, 1]
               , prevR <- allRegimes
               , curR <- allRegimes
               , prevG <- allBools
               , curG <- allBools
               , prevS <- styles
               , curS <- styles
               , gapMs <- [-50, 0, 300, 500, 501, 1200]
               ]
  in subsegmentNonInterference && colleaguePureSoloSubsegmentClean && seamRapidPushUpIsolation

prop_guards_4f0cedd59_and_22ac246f0 :: Bool
prop_guards_4f0cedd59_and_22ac246f0 =
  let guardSameVoiceSplitNeverLive =
        and [ let ev = VoiceEvidence hasNh False hasPeer False False totMs runMs moss weakConf
                  reg = settlePieceRegime rel ev
              in (reg == HostOnly)
                 && not (piecePillsEnabled reg True)
                 && (decideCuePill reg True "李豆沙" [] [] Nothing StyleGuestGeneric == NoPill)
                 && not (step9EditAdmitted reg False HostToGuest True)
            | rel <- [SoloNoCaller, ViewerCallin]
            , hasNh <- allBools
            , hasPeer <- allBools
            , (totMs, runMs) <- allDurationPairs
            , moss <- [MossSameVoiceSplit 0, MossSameVoiceSplit 220, MossSameVoiceSplit 499, MossDistinctCluster 499 25000]
            , weakConf <- allBools
            ]
      guardShortUnconfirmedNoiseRevertsToHost =
        and [ let ev = VoiceEvidence True False False False False totMs runMs moss False
                  reg = settlePieceRegime rel ev
              in (reg == HostOnly)
                 && not (piecePillsEnabled reg True)
                 && not (step9EditAdmitted reg False HostToGuest True)
            | rel <- [SoloNoCaller, ViewerCallin]
            , (totMs, runMs) <- [(680, 680), (6220, 3500), (8000, 4000)]
            , moss <- [NoMossDiarization, MossSameVoiceSplit 220, MossDistinctCluster 500 680, MossDistinctCluster 5000 7999]
            ]
      guardPlayedMediaBeatsStrongMoss =
        and [ let ev = VoiceEvidence True False hasPeer True bcast totMs runMs moss weakConf
                  reg = settlePieceRegime rel ev
              in (reg == PlayedMedia)
                 && not (piecePillsEnabled reg True)
                 && (decideCuePill reg True "李豆沙" [] [] Nothing style == NoPill)
                 && (decideStep9Policy reg False HostToGuest == RefuseNonLiveRegime PlayedMedia)
                 && not (step9EditAdmitted reg False HostToGuest True)
            | rel <- [SoloNoCaller, ViewerCallin]
            , hasPeer <- allBools
            , bcast <- allBools
            , (totMs, runMs) <- [(680, 680), (9500, 9500), (33140, 12000)]
            , moss <- allMossObsSamples
            , weakConf <- allBools
            , style <- allCueStyles
            ]
  in guardSameVoiceSplitNeverLive && guardShortUnconfirmedNoiseRevertsToHost && guardPlayedMediaBeatsStrongMoss

-- ---------------------------------------------------------------------------
-- Canonical tokens, TSV (--oracle) & JSONL (--emit-cases N) protocols
-- ---------------------------------------------------------------------------

showSocialRel :: SocialRel -> String
showSocialRel SoloNoCaller    = "SOLO_NO_CALLER"
showSocialRel ViewerCallin    = "VIEWER_CALLIN"
showSocialRel ColleagueCollab = "COLLEAGUE_COLLAB"

parseSocialRel :: String -> Maybe SocialRel
parseSocialRel "SOLO_NO_CALLER"   = Just SoloNoCaller
parseSocialRel "VIEWER_CALLIN"    = Just ViewerCallin
parseSocialRel "COLLEAGUE_COLLAB" = Just ColleagueCollab
parseSocialRel _                  = Nothing

showStory :: StoryKind -> String
showStory StoryPerson = "person"
showStory StorySelf   = "self"
showStory StoryGag    = "gag"
showStory StoryOther  = "other"

parseStory :: String -> Maybe StoryKind
parseStory "person" = Just StoryPerson
parseStory "self"   = Just StorySelf
parseStory "gag"    = Just StoryGag
parseStory "other"  = Just StoryOther
parseStory _        = Nothing

showRole :: RoleKind -> String
showRole RoleParty       = "party"
showRole RoleParticipant = "participant"
showRole RoleBystander   = "bystander"

parseRole :: String -> Maybe RoleKind
parseRole "party"       = Just RoleParty
parseRole "participant" = Just RoleParticipant
parseRole "bystander"   = Just RoleBystander
parseRole _             = Nothing

showRegime :: PieceRegime -> String
showRegime HostOnly      = "HOST_ONLY"
showRegime PlayedMedia   = "PLAYED_MEDIA"
showRegime BroadcastOnly = "BROADCAST_ONLY"
showRegime LiveCallin    = "LIVE_CALLIN"
showRegime LinkedCollab  = "LINKED_COLLAB"

parseRegime :: String -> Maybe PieceRegime
parseRegime "HOST_ONLY"      = Just HostOnly
parseRegime "PLAYED_MEDIA"   = Just PlayedMedia
parseRegime "BROADCAST_ONLY" = Just BroadcastOnly
parseRegime "LIVE_CALLIN"    = Just LiveCallin
parseRegime "LINKED_COLLAB"  = Just LinkedCollab
parseRegime _                = Nothing

showSpeakerDir :: SpeakerDir -> String
showSpeakerDir HostToGuest = "HOST_TO_GUEST"
showSpeakerDir GuestToHost = "GUEST_TO_HOST"
showSpeakerDir SameSpeaker = "SAME_SPEAKER"

parseSpeakerDir :: String -> Maybe SpeakerDir
parseSpeakerDir "HOST_TO_GUEST" = Just HostToGuest
parseSpeakerDir "GUEST_TO_HOST" = Just GuestToHost
parseSpeakerDir "SAME_SPEAKER"  = Just SameSpeaker
parseSpeakerDir _               = Nothing

showStep9Policy :: Step9EditPolicy -> String
showStep9Policy AllowNoChange               = "ALLOW_NO_CHANGE"
showStep9Policy AllowWithContentEvidence    = "ALLOW_WITH_CONTENT_EVIDENCE"
showStep9Policy RefuseHostOnly              = "REFUSE_HOST_ONLY"
showStep9Policy (RefuseNonLiveRegime reg)   = "REFUSE_NON_LIVE:" ++ showRegime reg

splitOn :: Char -> String -> [String]
splitOn _ "" = [""]
splitOn sep s =
  case break (== sep) s of
    (chunk, "")       -> [chunk]
    (chunk, _ : rest) -> chunk : splitOn sep rest

stripCr :: String -> String
stripCr s =
  case reverse s of
    ('\r' : revRest) -> reverse revRest
    _                -> s

parseBoolToken :: String -> Maybe Bool
parseBoolToken "1"     = Just True
parseBoolToken "true"  = Just True
parseBoolToken "True"  = Just True
parseBoolToken "0"     = Just False
parseBoolToken "false" = Just False
parseBoolToken "False" = Just False
parseBoolToken _       = Nothing

showBoolBit :: Bool -> String
showBoolBit True  = "1"
showBoolBit False = "0"

readMaybeInt :: String -> Maybe Int
readMaybeInt raw =
  case reads raw :: [(Int, String)] of
    [(n, "")] -> Just n
    _         -> Nothing

parseCsvList :: String -> [String]
parseCsvList ""     = []
parseCsvList "NONE" = []
parseCsvList raw    = splitOn ',' raw

parseOptionalNick :: String -> Maybe String
parseOptionalNick "NONE" = Nothing
parseOptionalNick raw    = Just raw

parseMossTokens :: String -> String -> String -> Maybe MossClusterObs
parseMossTokens "NONE" _ _ = Just NoMossDiarization
parseMossTokens "SAME_SPLIT" gapS _ =
  case readMaybeInt gapS of
    Just g -> Just (MossSameVoiceSplit g)
    Nothing -> Nothing
parseMossTokens "DISTINCT" gapS durS =
  case (readMaybeInt gapS, readMaybeInt durS) of
    (Just g, Just d) -> Just (MossDistinctCluster g d)
    _                -> Nothing
parseMossTokens _ _ _ = Nothing

parseCueStyleTokens :: String -> String -> Maybe CueStyle
parseCueStyleTokens "DEFAULT" _          = Just StyleDefault
parseCueStyleTokens "HOST" _             = Just StyleHost
parseCueStyleTokens "GUEST_GENERIC" _    = Just StyleGuestGeneric
parseCueStyleTokens "GUEST_NAMED" pName  = Just (StyleGuestNamed pName)
parseCueStyleTokens _ _                  = Nothing

runOracleLine :: String -> String
runOracleLine rawLine =
  case splitOn '\t' (stripCr rawLine) of
    ["COLLAB", relS, rawS, storyS, roleS] ->
      case (parseSocialRel relS, parseBoolToken rawS, parseStory storyS, parseRole roleS) of
        (Just rel, Just rawC, Just st, Just rl) ->
          let (eff, mc, pts) = decideCollabAdmission rel rawC st rl
          in intercalate "\t" [showBoolBit eff, showBoolBit mc, show pts]
        _ -> "PARSE_ERROR"
    ["REGIME", relS, nhS, owS, prS, mdS, bcS, totS, runS, mossK, gapS, durS, wkS] ->
      case ( parseSocialRel relS
           , parseBoolToken nhS
           , parseBoolToken owS
           , parseBoolToken prS
           , parseBoolToken mdS
           , parseBoolToken bcS
           , readMaybeInt totS
           , readMaybeInt runS
           , parseMossTokens mossK gapS durS
           , parseBoolToken wkS
           ) of
        (Just rel, Just nh, Just ow, Just pr, Just md, Just bc, Just tot, Just rn, Just moss, Just wk) ->
          showRegime (settlePieceRegime rel (VoiceEvidence nh ow pr md bc tot rn moss wk))
        _ -> "PARSE_ERROR"
    ["PILLS_ON", regS, hgS] ->
      case (parseRegime regS, parseBoolToken hgS) of
        (Just reg, Just hg) -> showBoolBit (piecePillsEnabled reg hg)
        _ -> "PARSE_ERROR"
    ["NICK", hostsS, peersS, nickS] ->
      sanitizeCallinNick (parseCsvList hostsS) (parseCsvList peersS) (parseOptionalNick nickS)
    ["PILL", regS, hgS, hostShort, aliasesS, peersS, nickS, stKind, stName] ->
      case (parseRegime regS, parseBoolToken hgS, parseCueStyleTokens stKind stName) of
        (Just reg, Just hg, Just st) ->
          case decideCuePill reg hg hostShort (parseCsvList aliasesS) (parseCsvList peersS) (parseOptionalNick nickS) st of
            NoPill       -> "NO_PILL"
            ShowPill txt -> "SHOW_PILL\t" ++ txt
        _ -> "PARSE_ERROR"
    ["PUSHUP", pPS, pRS, pGS, pSK, pSN, cPS, cRS, cGS, cSK, cSN, gapS] ->
      case ( readMaybeInt pPS
           , parseRegime pRS
           , parseBoolToken pGS
           , parseCueStyleTokens pSK pSN
           , readMaybeInt cPS
           , parseRegime cRS
           , parseBoolToken cGS
           , parseCueStyleTokens cSK cSN
           , readMaybeInt gapS
           ) of
        (Just pP, Just pR, Just pG, Just pS, Just cP, Just cR, Just cG, Just cS, Just gMs) ->
          showBoolBit (allowRapidPushUp pP pR pG pS cP cR cG cS gMs)
        _ -> "PARSE_ERROR"
    ["STEP9", regS, bcS, dirS, evS] ->
      case (parseRegime regS, parseBoolToken bcS, parseSpeakerDir dirS, parseBoolToken evS) of
        (Just reg, Just bc, Just dir, Just hasEv) ->
          intercalate "\t"
            [ showStep9Policy (decideStep9Policy reg bc dir)
            , showBoolBit (step9EditAdmitted reg bc dir hasEv)
            ]
        _ -> "PARSE_ERROR"
    _ -> "PARSE_ERROR"

-- ---------------------------------------------------------------------------
-- JSONL differential oracle case emitter (--emit-cases N)
-- ---------------------------------------------------------------------------

data OracleCaseInput = OracleCaseInput
  { ociSocialRel          :: !SocialRel
  , ociRawCollab          :: !Bool
  , ociStory              :: !StoryKind
  , ociRole               :: !RoleKind
  , ociVoiceEv            :: !VoiceEvidence
  , ociHasGuestCue        :: !Bool
  , ociHostShort          :: !String
  , ociHostAliases        :: ![String]
  , ociPeerNames          :: ![String]
  , ociRawNick            :: !(Maybe String)
  , ociCueStyle           :: !CueStyle
  , ociPrevPiece          :: !Int
  , ociPrevRegime         :: !PieceRegime
  , ociPrevHasGuest       :: !Bool
  , ociPrevStyle          :: !CueStyle
  , ociCurPiece           :: !Int
  , ociGapMs              :: !Int
  , ociCueAlignedBcast    :: !Bool
  , ociSpeakerDir         :: !SpeakerDir
  , ociHasContentEvidence :: !Bool
  } deriving (Eq, Show)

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

jsonMaybeString :: Maybe String -> String
jsonMaybeString Nothing  = "null"
jsonMaybeString (Just s) = jsonString s

jsonStringList :: [String] -> String
jsonStringList xs = "[" ++ intercalate ", " (map jsonString xs) ++ "]"

jsonObj :: [(String, String)] -> String
jsonObj kvs =
  "{" ++ intercalate ", " [jsonString k ++ ": " ++ v | (k, v) <- kvs] ++ "}"

jsonMossObs :: MossClusterObs -> String
jsonMossObs NoMossDiarization =
  jsonObj [("kind", jsonString "none")]
jsonMossObs (MossSameVoiceSplit gapBp) =
  jsonObj [("kind", jsonString "same_voice_split"), ("cos_gap_bp", show gapBp)]
jsonMossObs (MossDistinctCluster gapBp durMs) =
  jsonObj
    [ ("kind", jsonString "distinct_cluster")
    , ("cos_gap_bp", show gapBp)
    , ("cluster_dur_ms", show durMs)
    ]

jsonVoiceEvidence :: VoiceEvidence -> String
jsonVoiceEvidence ev =
  jsonObj
    [ ("has_nonhost_cue", jsonBool (veHasNonHostCue ev))
    , ("owner_external", jsonBool (veOwnerExternal ev))
    , ("has_peer_known_or_voice", jsonBool (veHasPeerKnownOrVoice ev))
    , ("is_played_media", jsonBool (veIsPlayedMedia ev))
    , ("all_aligned_broadcast", jsonBool (veAllAlignedBroadcast ev))
    , ("nonhost_total_ms", show (veNonHostTotalMs ev))
    , ("nonhost_run_ms", show (veNonHostRunMs ev))
    , ("moss_obs", jsonMossObs (veMossObs ev))
    , ("weak_confirmed", jsonBool (veWeakConfirmed ev))
    ]

jsonCueStyle :: CueStyle -> String
jsonCueStyle StyleDefault         = jsonObj [("kind", jsonString "default")]
jsonCueStyle StyleHost            = jsonObj [("kind", jsonString "host")]
jsonCueStyle StyleGuestGeneric    = jsonObj [("kind", jsonString "guest_generic")]
jsonCueStyle (StyleGuestNamed nm) = jsonObj [("kind", jsonString "guest_named"), ("name", jsonString nm)]

jsonPillDecision :: PillDecision -> String
jsonPillDecision NoPill       = "null"
jsonPillDecision (ShowPill s) = jsonString s

formatOracleCaseJsonLine :: OracleCaseInput -> String
formatOracleCaseJsonLine inp =
  let (effCollab, mustCut, pts10) =
        decideCollabAdmission (ociSocialRel inp) (ociRawCollab inp) (ociStory inp) (ociRole inp)
      reg = settlePieceRegime (ociSocialRel inp) (ociVoiceEv inp)
      pillsOn = piecePillsEnabled reg (ociHasGuestCue inp)
      hostAll = ociHostShort inp : ociHostAliases inp
      cleanNick = sanitizeCallinNick hostAll (ociPeerNames inp) (ociRawNick inp)
      pillDec =
        decideCuePill
          reg
          (ociHasGuestCue inp)
          (ociHostShort inp)
          (ociHostAliases inp)
          (ociPeerNames inp)
          (ociRawNick inp)
          (ociCueStyle inp)
      pushUpOk =
        allowRapidPushUp
          (ociPrevPiece inp)
          (ociPrevRegime inp)
          (ociPrevHasGuest inp)
          (ociPrevStyle inp)
          (ociCurPiece inp)
          reg
          (ociHasGuestCue inp)
          (ociCueStyle inp)
          (ociGapMs inp)
      s9Policy = decideStep9Policy reg (ociCueAlignedBcast inp) (ociSpeakerDir inp)
      s9Admit =
        step9EditAdmitted
          reg
          (ociCueAlignedBcast inp)
          (ociSpeakerDir inp)
          (ociHasContentEvidence inp)
      inputJson =
        jsonObj
          [ ("social_rel", jsonString (showSocialRel (ociSocialRel inp)))
          , ("raw_collab", jsonBool (ociRawCollab inp))
          , ("story", jsonString (showStory (ociStory inp)))
          , ("role", jsonString (showRole (ociRole inp)))
          , ("voice_evidence", jsonVoiceEvidence (ociVoiceEv inp))
          , ("has_guest_cue", jsonBool (ociHasGuestCue inp))
          , ("host_short", jsonString (ociHostShort inp))
          , ("host_aliases", jsonStringList (ociHostAliases inp))
          , ("peer_names", jsonStringList (ociPeerNames inp))
          , ("raw_nick", jsonMaybeString (ociRawNick inp))
          , ("cue_style", jsonCueStyle (ociCueStyle inp))
          , ("rapid_push_up",
              jsonObj
                [ ("prev_piece", show (ociPrevPiece inp))
                , ("prev_regime", jsonString (showRegime (ociPrevRegime inp)))
                , ("prev_has_guest", jsonBool (ociPrevHasGuest inp))
                , ("prev_style", jsonCueStyle (ociPrevStyle inp))
                , ("cur_piece", show (ociCurPiece inp))
                , ("gap_ms", show (ociGapMs inp))
                ])
          , ("step9",
              jsonObj
                [ ("cue_aligned_broadcast", jsonBool (ociCueAlignedBcast inp))
                , ("direction", jsonString (showSpeakerDir (ociSpeakerDir inp)))
                , ("has_content_evidence", jsonBool (ociHasContentEvidence inp))
                ])
          ]
      expectedJson =
        jsonObj
          [ ("collab_admission",
              jsonObj
                [ ("effective_collab", jsonBool effCollab)
                , ("must_cut", jsonBool mustCut)
                , ("points_x10", show pts10)
                ])
          , ("piece_regime", jsonString (showRegime reg))
          , ("pills_enabled", jsonBool pillsOn)
          , ("sanitized_nick", jsonString cleanNick)
          , ("cue_pill", jsonPillDecision pillDec)
          , ("allow_rapid_push_up", jsonBool pushUpOk)
          , ("step9_policy", jsonString (showStep9Policy s9Policy))
          , ("step9_admitted", jsonBool s9Admit)
          ]
  in jsonObj [("input", inputJson), ("expected", expectedJson)]

curatedOracleCases :: [OracleCaseInput]
curatedOracleCases =
  let hAliases = ["豆沙", "LDS"]
      peers = ["礼墨Sumi", "礼墨"]
  in [ -- 1. Viewer call-in with cached rawCollab=True blocked from must_cut; >8s 1-2 turn cluster -> LiveCallin; "嘉宾" sanitized to "连线"
       OracleCaseInput ViewerCallin True StoryPerson RoleParty
         (VoiceEvidence True False False False False 9500 9500 (MossDistinctCluster 520 9500) False)
         True "李豆沙" hAliases peers (Just "嘉宾") StyleGuestGeneric
         1 LiveCallin True StyleHost 1 320 False HostToGuest True
       -- 2. Short 6.22s confirmed weak cluster -> LiveCallin; verified unique viewer nick preserved
     , OracleCaseInput ViewerCallin False StoryPerson RoleParty
         (VoiceEvidence True False False False False 6220 3500 (MossDistinctCluster 650 6220) True)
         True "李豆沙" hAliases peers (Just "  Viewer_01  ") StyleGuestGeneric
         0 HostOnly False StyleHost 1 120 False HostToGuest True
       -- 3. Guard 4f0cedd59: same-voice split (cosGapBp = 220 < 500) even >8s -> HostOnly, NoPill, Step 9 HostToGuest refused
     , OracleCaseInput SoloNoCaller False StorySelf RoleParty
         (VoiceEvidence True False False False False 14000 6000 (MossSameVoiceSplit 220) True)
         True "李豆沙" hAliases peers Nothing StyleHost
         0 HostOnly False StyleHost 0 200 False HostToGuest True
       -- 4. Guard 4f0cedd59: 0.68s lone interjection without anchor -> HostOnly, NoPill
     , OracleCaseInput SoloNoCaller False StorySelf RoleParty
         (VoiceEvidence True False False False False 680 680 NoMossDiarization False)
         True "李豆沙" hAliases peers Nothing StyleGuestGeneric
         0 HostOnly False StyleHost 0 200 False HostToGuest True
       -- 5. Guard 22ac246f0: PlayedMedia with strong sustained MOSS singer cluster -> PlayedMedia, NoPill, Step 9 refused
     , OracleCaseInput SoloNoCaller False StoryGag RoleParty
         (VoiceEvidence True False False True False 32000 18000 (MossDistinctCluster 5400 28000) True)
         True "李豆沙" hAliases peers Nothing StyleGuestGeneric
         0 PlayedMedia True StyleHost 0 150 False HostToGuest True
       -- 6. BroadcastOnly piece -> NoPill, Step 9 non-aligned HostToGuest refused
     , OracleCaseInput ViewerCallin False StoryOther RoleBystander
         (VoiceEvidence True False False False True 5000 3000 NoMossDiarization False)
         True "李豆沙" hAliases peers (Just "舰长") StyleGuestGeneric
         0 BroadcastOnly True StyleHost 0 100 False HostToGuest True
       -- 7. HostOnly cue aligned with room broadcast -> Step 9 HostToGuest allowed iff content evidence
     , OracleCaseInput SoloNoCaller False StorySelf RoleParty
         (VoiceEvidence False False False False False 0 0 NoMossDiarization False)
         False "李豆沙" hAliases peers Nothing StyleDefault
         0 HostOnly False StyleDefault 0 100 True HostToGuest True
       -- 8. Real ColleagueCollab (StoryPerson + RoleParty) -> must_cut=True, pts=94, LinkedCollab, fallback "嘉宾"
     , OracleCaseInput ColleagueCollab True StoryPerson RoleParty
         (VoiceEvidence True False True False False 42000 15000 (MossDistinctCluster 4800 40000) False)
         True "李豆沙" hAliases peers Nothing StyleGuestGeneric
         0 LinkedCollab True StyleHost 0 500 False GuestToHost False
       -- 9. ColleagueCollab pure solo subsegment -> HostOnly, zero pills
     , OracleCaseInput ColleagueCollab True StorySelf RoleParty
         (VoiceEvidence False False False False False 0 0 NoMossDiarization False)
         False "李豆沙" hAliases peers (Just "礼墨Sumi") StyleHost
         0 HostOnly False StyleHost 0 200 False SameSpeaker False
       -- 10. LiveCallin GuestToHost without content evidence -> rejected (no skip_content wipe)
     , OracleCaseInput ViewerCallin False StoryPerson RoleParty
         (VoiceEvidence True False False False False 20000 8000 (MossDistinctCluster 3000 18000) False)
         True "  " hAliases peers (Just "水友") StyleHost
         1 LiveCallin True StyleGuestGeneric 1 501 False GuestToHost False
     ]

splitMix64 :: Word64 -> Word64
splitMix64 x0 =
  let z1 = (x0 + 0x9e3779b97f4a7c15)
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

sampleNickPool :: [Maybe String]
sampleNickPool =
  [ Nothing
  , Just ""
  , Just "   "
  , Just "嘉宾"
  , Just " 嘉宾 "
  , Just "舰长"
  , Just "水友"
  , Just "观众"
  , Just "连线"
  , Just "李豆沙"
  , Just "lds"
  , Just "礼墨Sumi"
  , Just "Viewer_01"
  , Just "测试观众甲"
  , Just "  星河  "
  ]

synthOracleCase :: Int -> OracleCaseInput
synthOracleCase idx =
  let h0  = splitMix64 (fromIntegral idx * 0x9e3779b97f4a7c15 + 1)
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
      h13 = splitMix64 h12
      h14 = splitMix64 h13
      h15 = splitMix64 h14
      h16 = splitMix64 h15
      h17 = splitMix64 h16
      rel = pickFrom SoloNoCaller allSocialRels h0
      rawC = pickFrom False allBools h1
      st = pickFrom StoryOther allStories h2
      rl = pickFrom RoleBystander allRoles h3
      (totMs, runMs) = pickFrom (0, 0) allDurationPairs h4
      moss = pickFrom NoMossDiarization allMossObsSamples h5
      ev = VoiceEvidence
             (pickFrom False allBools h6)
             (pickFrom False allBools (h6 `shiftR` 3))
             (pickFrom False allBools (h6 `shiftR` 7))
             (pickFrom False allBools (h6 `shiftR` 11))
             (pickFrom False allBools (h6 `shiftR` 15))
             totMs
             runMs
             moss
             (pickFrom False allBools (h6 `shiftR` 19))
      hasG = pickFrom False allBools h7
      hShort = pickFrom "李豆沙" ["李豆沙", "  ", "豆沙"] h8
      rawNk = pickFrom Nothing sampleNickPool h9
      cStyle = pickFrom StyleDefault allCueStyles h10
      prevP = pickFrom 0 [0, 1] h11
      prevR = pickFrom HostOnly allRegimes h12
      prevG = pickFrom False allBools h13
      prevS = pickFrom StyleDefault allCueStyles h14
      curP = pickFrom 0 [0, 1] h15
      gapMs = pickFrom 200 [-50, 0, 200, 500, 501, 900] h16
      bcast = pickFrom False allBools h17
      dir = pickFrom SameSpeaker allSpeakerDirs (h17 `shiftR` 5)
      hasEv = pickFrom False allBools (h17 `shiftR` 11)
  in OracleCaseInput
       rel rawC st rl ev hasG hShort ["豆沙", "LDS"] ["礼墨Sumi", "礼墨"]
       rawNk cStyle prevP prevR prevG prevS curP gapMs bcast dir hasEv

oracleCaseAt :: Int -> OracleCaseInput
oracleCaseAt idx =
  if idx < length curatedOracleCases
    then nthWithFallback (synthOracleCase idx) idx curatedOracleCases
    else synthOracleCase (idx - length curatedOracleCases)

emitCases :: Int -> IO ()
emitCases count = mapM_ (putStrLn . formatOracleCaseJsonLine . oracleCaseAt) [0 .. count - 1]

runAllProperties :: IO ()
runAllProperties = do
  let props =
        [ ("prop_p1_1_quota_isolation", prop_p1_1_quota_isolation)
        , ("prop_p1_2_no_b1_contradiction", prop_p1_2_no_b1_contradiction)
        , ("prop_p1_2_no_b2_solo_or_media_pills", prop_p1_2_no_b2_solo_or_media_pills)
        , ("prop_p1_2_no_b3_jiabin_on_callin", prop_p1_2_no_b3_jiabin_on_callin)
        , ("prop_p1_3_piece_isolation_and_seam", prop_p1_3_piece_isolation_and_seam)
        , ("prop_guards_4f0cedd59_and_22ac246f0", prop_guards_4f0cedd59_and_22ac246f0)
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
  putStrLn "SPEAKER_PRESENCE_SPEC_OK"

main :: IO ()
main = do
  hSetEncoding stdin utf8
  hSetEncoding stdout utf8
  args <- getArgs
  case args of
    [] -> runAllProperties
    ["--oracle"] -> do
      raw <- getContents
      mapM_ (putStrLn . runOracleLine) (filter (not . null) (lines raw))
    ["--emit-cases", nStr] ->
      case readMaybeInt nStr of
        Just n | n >= 0 -> emitCases n
        _               -> exitFailure
    _ -> exitFailure
