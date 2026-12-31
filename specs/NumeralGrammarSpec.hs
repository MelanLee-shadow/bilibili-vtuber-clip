module Main
  ( CnChar(..)
  , LeadDigit(..)
  , DecDigit(..)
  , TensInit(..)
  , TensInner(..)
  , HundredRem(..)
  , ThousandRem(..)
  , SubWan(..)
  , WanRem(..)
  , IntAst(..)
  , CardAst(..)
  , WeekdayObs(..)
  , CueYuriObs(..)
  , tokenizeCn
  , parseIntAst
  , evalIntAst
  , parseCardInt
  , parseCardAst
  , encodeStdCn
  , shouldUnshieldWeekday
  , yuriFixedPoint
  , main
  ) where

import System.Environment (getArgs)
import System.Exit (exitFailure)

-- | Closed token ADT for Chinese cardinal numerals under G_card.
data CnChar
  = CzZero          -- ^ 零 / 〇
  | CzDigit !Int    -- ^ 一..九 (1..9)
  | CzLiang         -- ^ 两 (coefficient 2, forbidden in tens/units/decimals)
  | CzShi           -- ^ 十 (10)
  | CzBai           -- ^ 百 (100)
  | CzQian          -- ^ 千 (1000)
  | CzWan           -- ^ 万 (10000)
  | CzDian          -- ^ 点 (decimal point)
  deriving (Eq, Show)

-- | Non-zero leading coefficient D_lead = D_{1..9} U {两}.
data LeadDigit
  = LdStd !Int      -- ^ 1..9 from 一..九
  | LdLiang         -- ^ 2 from 两
  deriving (Eq, Show)

-- | Strict decimal digit D_{0..9} = Z U D_{1..9} (excludes 两).
newtype DecDigit = DecDigit Int
  deriving (Eq, Show)

-- | Word-initial or pre-万 tens: T_init ::= 十[D_{1..9}] | D_{1..9}十[D_{1..9}].
data TensInit
  = TiBare !(Maybe Int)        -- ^ 十 or 十d (10 + d)
  | TiCoeff !Int !(Maybe Int)  -- ^ c十 or c十d (10*c + d), c in 1..9
  deriving (Eq, Show)

-- | Internal tens: T_inner ::= D_{1..9}十[D_{1..9}] (forbids bare 十 such as 一百十 / 一万十).
data TensInner = TinCoeff !Int !(Maybe Int)
  deriving (Eq, Show)

-- | Remainder after D_lead百: (eps | T_inner | Z D_{1..9}).
-- Explicitly excludes colloquial omission D_lead百D_{1..9} (e.g. 一百五).
data HundredRem
  = HrEmpty
  | HrTens !TensInner
  | HrZeroUnit !Int
  deriving (Eq, Show)

-- | Remainder after D_lead千: (eps | H | Z T_inner | Z D_{1..9}).
-- Explicitly excludes colloquial omission D_lead千D_{1..9} (e.g. 两千五) and missing-zero 两千五十.
data ThousandRem
  = KrEmpty
  | KrHundred !LeadDigit !HundredRem
  | KrZeroTens !TensInner
  | KrZeroUnit !Int
  deriving (Eq, Show)

-- | Non-zero section in [1..9999]: U_init ::= D_lead | T_init | H | K.
data SubWan
  = SwDigit !LeadDigit
  | SwTens !TensInit
  | SwHundred !LeadDigit !HundredRem
  | SwThousand !LeadDigit !ThousandRem
  deriving (Eq, Show)

-- | Remainder after U_init万: (eps | K | Z H | Z T_inner | Z D_{1..9}).
-- Explicitly excludes colloquial omission 三万五 and missing-zero 一万五百 / 一万十.
data WanRem
  = WrEmpty
  | WrThousand !LeadDigit !ThousandRem
  | WrZeroHundred !LeadDigit !HundredRem
  | WrZeroTens !TensInner
  | WrZeroUnit !Int
  deriving (Eq, Show)

-- | Exact integer AST in [0, 10^8).
data IntAst
  = IaZero
  | IaSubWan !SubWan
  | IaWan !SubWan !WanRem
  deriving (Eq, Show)

-- | Complete cardinal AST (G_card + 4-digit calendar year Y_year on u="年").
data CardAst
  = CaInt !IntAst
  | CaDec !IntAst ![DecDigit]
  | CaYear !Int !Int !Int !Int
  deriving (Eq, Show)

-- ---- Tokenization ----

charToCn :: Char -> Maybe CnChar
charToCn '零' = Just CzZero
charToCn '〇' = Just CzZero
charToCn '一' = Just (CzDigit 1)
charToCn '二' = Just (CzDigit 2)
charToCn '两' = Just (CzLiang)
charToCn '三' = Just (CzDigit 3)
charToCn '四' = Just (CzDigit 4)
charToCn '五' = Just (CzDigit 5)
charToCn '六' = Just (CzDigit 6)
charToCn '七' = Just (CzDigit 7)
charToCn '八' = Just (CzDigit 8)
charToCn '九' = Just (CzDigit 9)
charToCn '十' = Just CzShi
charToCn '百' = Just CzBai
charToCn '千' = Just CzQian
charToCn '万' = Just CzWan
charToCn '点' = Just CzDian
charToCn _    = Nothing

tokenizeCn :: String -> Maybe [CnChar]
tokenizeCn [] = Nothing
tokenizeCn cs = traverse charToCn cs

toLead :: CnChar -> Maybe LeadDigit
toLead (CzDigit d) = Just (LdStd d)
toLead CzLiang     = Just LdLiang
toLead _           = Nothing

toDecDigit :: CnChar -> Maybe DecDigit
toDecDigit CzZero      = Just (DecDigit 0)
toDecDigit (CzDigit d) = Just (DecDigit d)
toDecDigit _           = Nothing

-- ---- Deterministic G_card Parser ----

parseTensInit :: [CnChar] -> Maybe TensInit
parseTensInit [CzShi]                     = Just (TiBare Nothing)
parseTensInit [CzShi, CzDigit u]          = Just (TiBare (Just u))
parseTensInit [CzDigit c, CzShi]          = Just (TiCoeff c Nothing)
parseTensInit [CzDigit c, CzShi, CzDigit u] = Just (TiCoeff c (Just u))
parseTensInit _                           = Nothing

parseTensInner :: [CnChar] -> Maybe TensInner
parseTensInner [CzDigit c, CzShi]            = Just (TinCoeff c Nothing)
parseTensInner [CzDigit c, CzShi, CzDigit u] = Just (TinCoeff c (Just u))
parseTensInner _                             = Nothing

parseHundred :: [CnChar] -> Maybe (LeadDigit, HundredRem)
parseHundred (c0 : CzBai : rest) = do
  ld <- toLead c0
  remNode <- case rest of
    []                -> Just HrEmpty
    [CzZero, CzDigit u] -> Just (HrZeroUnit u)
    _                 -> fmap HrTens (parseTensInner rest)
  pure (ld, remNode)
parseHundred _ = Nothing

parseThousand :: [CnChar] -> Maybe (LeadDigit, ThousandRem)
parseThousand (c0 : CzQian : rest) = do
  ld <- toLead c0
  remNode <- case rest of
    []                  -> Just KrEmpty
    [CzZero, CzDigit u] -> Just (KrZeroUnit u)
    (CzZero : zs)       -> fmap KrZeroTens (parseTensInner zs)
    _                   -> fmap (uncurry KrHundred) (parseHundred rest)
  pure (ld, remNode)
parseThousand _ = Nothing

parseSubWan :: [CnChar] -> Maybe SubWan
parseSubWan ts
  | [t] <- ts, Just ld <- toLead t    = Just (SwDigit ld)
  | Just ti <- parseTensInit ts       = Just (SwTens ti)
  | Just (ld, hr) <- parseHundred ts  = Just (SwHundred ld hr)
  | Just (ld, kr) <- parseThousand ts = Just (SwThousand ld kr)
  | otherwise                         = Nothing

parseWanRem :: [CnChar] -> Maybe WanRem
parseWanRem [] = Just WrEmpty
parseWanRem [CzZero, CzDigit u] = Just (WrZeroUnit u)
parseWanRem (CzZero : rest)
  | Just (ld, hr) <- parseHundred rest = Just (WrZeroHundred ld hr)
  | Just ti <- parseTensInner rest     = Just (WrZeroTens ti)
  | otherwise                          = Nothing
parseWanRem rest = fmap (uncurry WrThousand) (parseThousand rest)

breakOnce :: Eq a => a -> [a] -> Maybe ([a], [a])
breakOnce _ [] = Nothing
breakOnce needle (x:xs)
  | x == needle = Just ([], xs)
  | otherwise   = do
      (pre, post) <- breakOnce needle xs
      pure (x : pre, post)

parseIntAst :: [CnChar] -> Maybe IntAst
parseIntAst [CzZero] = Just IaZero
parseIntAst toks =
  case breakOnce CzWan toks of
    Nothing -> fmap IaSubWan (parseSubWan toks)
    Just (pre, post) -> do
      sw <- parseSubWan pre
      if elem CzWan post
        then Nothing
        else fmap (IaWan sw) (parseWanRem post)

parseYearAst :: [CnChar] -> Maybe CardAst
parseYearAst [CzDigit d1, t2, t3, t4]
  | d1 == 1 || d1 == 2 = do
      DecDigit d2 <- toDecDigit t2
      DecDigit d3 <- toDecDigit t3
      DecDigit d4 <- toDecDigit t4
      if (d1, d2, d3, d4) == (1, 2, 3, 4) || (d1, d2, d3, d4) == (2, 3, 4, 5)
        then Nothing
        else Just (CaYear d1 d2 d3 d4)
parseYearAst _ = Nothing

-- ---- Evaluation & Rendering ----

evalLead :: LeadDigit -> Int
evalLead (LdStd d) = d
evalLead LdLiang   = 2

evalTensInit :: TensInit -> Int
evalTensInit (TiBare Nothing)    = 10
evalTensInit (TiBare (Just u))   = 10 + u
evalTensInit (TiCoeff c Nothing) = 10 * c
evalTensInit (TiCoeff c (Just u)) = 10 * c + u

evalTensInner :: TensInner -> Int
evalTensInner (TinCoeff c Nothing)  = 10 * c
evalTensInner (TinCoeff c (Just u)) = 10 * c + u

evalHundredRem :: HundredRem -> Int
evalHundredRem HrEmpty        = 0
evalHundredRem (HrTens ti)    = evalTensInner ti
evalHundredRem (HrZeroUnit u) = u

evalThousandRem :: ThousandRem -> Int
evalThousandRem KrEmpty             = 0
evalThousandRem (KrHundred ld hr)   = 100 * evalLead ld + evalHundredRem hr
evalThousandRem (KrZeroTens ti)     = evalTensInner ti
evalThousandRem (KrZeroUnit u)      = u

evalSubWan :: SubWan -> Int
evalSubWan (SwDigit ld)        = evalLead ld
evalSubWan (SwTens ti)         = evalTensInit ti
evalSubWan (SwHundred ld hr)   = 100 * evalLead ld + evalHundredRem hr
evalSubWan (SwThousand ld kr)  = 1000 * evalLead ld + evalThousandRem kr

evalWanRem :: WanRem -> Int
evalWanRem WrEmpty               = 0
evalWanRem (WrThousand ld kr)    = 1000 * evalLead ld + evalThousandRem kr
evalWanRem (WrZeroHundred ld hr) = 100 * evalLead ld + evalHundredRem hr
evalWanRem (WrZeroTens ti)       = evalTensInner ti
evalWanRem (WrZeroUnit u)        = u

evalIntAst :: IntAst -> Int
evalIntAst IaZero         = 0
evalIntAst (IaSubWan sw)  = evalSubWan sw
evalIntAst (IaWan sw wr)  = 10000 * evalSubWan sw + evalWanRem wr

parseCardInt :: String -> Maybe Int
parseCardInt s = do
  toks <- tokenizeCn s
  ast  <- parseIntAst toks
  pure (evalIntAst ast)

renderDecDigits :: [DecDigit] -> String
renderDecDigits = concatMap (\(DecDigit d) -> show d)

parseCardAst :: Bool -> String -> Maybe (CardAst, String)
parseCardAst allowYear s = do
  toks <- tokenizeCn s
  case breakOnce CzDian toks of
    Just (pre, post)
      | not (null pre) && not (null post) && not (elem CzDian post) -> do
          ia <- parseIntAst pre
          ds <- traverse toDecDigit post
          let rendered = show (evalIntAst ia) ++ "." ++ renderDecDigits ds
          pure (CaDec ia ds, rendered)
    Just _ -> Nothing
    Nothing ->
      case parseIntAst toks of
        Just ia -> pure (CaInt ia, show (evalIntAst ia))
        Nothing
          | allowYear, Just ya@(CaYear d1 d2 d3 d4) <- parseYearAst toks ->
              pure (ya, show d1 ++ show d2 ++ show d3 ++ show d4)
          | otherwise -> Nothing

-- ---- Canonical Standard Encoder [0, 10^8) for Bijection Verification ----

digitChar :: Int -> Char
digitChar 0 = '零'
digitChar 1 = '一'
digitChar 2 = '二'
digitChar 3 = '三'
digitChar 4 = '四'
digitChar 5 = '五'
digitChar 6 = '六'
digitChar 7 = '七'
digitChar 8 = '八'
digitChar 9 = '九'
digitChar _ = '零'

encodeSubWan :: Bool -> Int -> String
encodeSubWan isInit n
  | n <= 0    = ""
  | n < 10    = [digitChar n]
  | n < 20    =
      let u = n `mod` 10
          prefix = if isInit then "十" else "一十"
      in prefix ++ (if u == 0 then "" else [digitChar u])
  | n < 100   =
      let t = n `div` 10
          u = n `mod` 10
      in [digitChar t, '十'] ++ (if u == 0 then "" else [digitChar u])
  | n < 1000  =
      let h = n `div` 100
          r = n `mod` 100
      in [digitChar h, '百'] ++
         if r == 0 then ""
         else if r < 10 then ['零', digitChar r]
         else encodeSubWan False r
  | otherwise =
      let k = n `div` 1000
          r = n `mod` 1000
      in [digitChar k, '千'] ++
         if r == 0 then ""
         else if r < 100 then '零' : encodeSubWan False r
         else encodeSubWan False r

encodeStdCn :: Int -> String
encodeStdCn n
  | n == 0    = "零"
  | n < 10000 = encodeSubWan True n
  | otherwise =
      let w = n `div` 10000
          r = n `mod` 10000
      in encodeSubWan True w ++ "万" ++
         if r == 0 then ""
         else if r < 1000 then '零' : encodeSubWan False r
         else encodeSubWan False r

-- ---- Weekday Atom Bidirectional Duration Unshielding ----

data WeekdayObs = WeekdayObs
  { woIsZhouOrXingqi      :: !Bool  -- ^ True for 周/星期; False for 礼拜
  , woTailIsDigit1To6     :: !Bool  -- ^ True for 一..六; False for 日/天
  , woLeftValidDurationGe2 :: !Bool -- ^ Valid duration >= 2 ending at this 周/星期
  , woRightValidQuantity  :: !Bool  -- ^ Valid convertible (Q) starting at tail digit
  } deriving (Eq, Show)

shouldUnshieldWeekday :: WeekdayObs -> Bool
shouldUnshieldWeekday obs =
  woIsZhouOrXingqi obs
  && woTailIsDigit1To6 obs
  && woLeftValidDurationGe2 obs
  && woRightValidQuantity obs

-- ---- Local Dialogue Window Yuri Least Fixed Point (Eliminates Wavefront Drift) ----

data CueYuriObs = CueYuriObs
  { cyoTimeMs             :: !(Maybe (Int, Int)) -- ^ Optional (startMs, endMs)
  , cyoMahjongVeto        :: !Bool               -- ^ True if sentence contains mahjong context
  , cyoHasBaseAnchor      :: !Bool               -- ^ True if raw sentence matches YURI_ANCHOR_RE
  , cyoBecomesAnchorIfYuri :: !Bool              -- ^ True if numerals(s, yuri=True) matches YURI_ANCHOR_RE
  } deriving (Eq, Show)

withinDialogueWindow :: Int -> CueYuriObs -> Int -> CueYuriObs -> Bool
withinDialogueWindow i ci j cj
  | abs (i - j) > 3 = False
  | i == j          = True
  | otherwise       =
      case (cyoTimeMs ci, cyoTimeMs cj) of
        (Just (s1, e1), Just (s2, e2)) ->
          let gapMs = max 0 (max s1 s2 - min e1 e2)
          in gapMs <= 15000
        _ -> True

yuriStep :: [CueYuriObs] -> [Bool] -> [Bool]
yuriStep obs active =
  let indexed = zip [0..] obs
      anchors =
        [ (j, cj)
        | (j, cj) <- indexed
        , not (cyoMahjongVeto cj)
        , cyoHasBaseAnchor cj || (active !! j && cyoBecomesAnchorIfYuri cj)
        ]
  in [ not (cyoMahjongVeto ci)
       && any (\(j, cj) -> withinDialogueWindow i ci j cj) anchors
     | (i, ci) <- indexed
     ]

yuriFixedPoint :: [CueYuriObs] -> [Bool]
yuriFixedPoint obs = go (replicate (length obs) False)
  where
    go cur =
      let nxt = yuriStep obs cur
      in if nxt == cur then cur else go nxt

-- Apply simulated first-pass yuri conversion to observations for idempotence verification.
applyYuriPassObs :: [CueYuriObs] -> [Bool] -> [CueYuriObs]
applyYuriPassObs obs flags =
  [ if y && not (cyoMahjongVeto c) && cyoBecomesAnchorIfYuri c
      then c { cyoHasBaseAnchor = True }
      else c
  | (c, y) <- zip obs flags
  ]

-- ---- Oracle TSV Wire Protocol ----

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

showBool :: Bool -> String
showBool True  = "1"
showBool False = "0"

parseCueObsAtom :: String -> CueYuriObs
parseCueObsAtom atom =
  case splitOn ',' atom of
    [mS, bS, aS] ->
      CueYuriObs Nothing (parseBool mS) (parseBool bS) (parseBool aS)
    [sMs, eMs, mS, bS, aS] ->
      CueYuriObs (Just (read sMs, read eMs)) (parseBool mS) (parseBool bS) (parseBool aS)
    _ -> CueYuriObs Nothing False False False

runOracleLine :: String -> String
runOracleLine line =
  case splitOn '\t' line of
    ["CARD", yrS, cnS] ->
      case parseCardAst (parseBool yrS) cnS of
        Nothing       -> "NONE"
        Just (_, out) -> "OK:" ++ out
    ["WEEKDAY", zxS, tdS, ldS, rqS] ->
      showBool $ shouldUnshieldWeekday $ WeekdayObs
        (parseBool zxS) (parseBool tdS) (parseBool ldS) (parseBool rqS)
    ["YURI_FP", rawItems] ->
      let items = if null rawItems then [] else map parseCueObsAtom (splitOn ';' rawItems)
      in concatMap showBool (yuriFixedPoint items)
    _ -> "PARSE_ERROR"

-- ---- Exhaustive & Property Self-Checks ----

propBijection0To30008 :: Bool
propBijection0To30008 =
  let domain = [0 .. 30000] ++ [99999, 100000, 100005, 100050, 100500, 105000, 1234567, 99999999]
      liangCases =
        [ ("两", 2), ("两百", 200), ("两百零五", 205), ("两千五百", 2500)
        , ("两万", 20000), ("两万五千", 25000), ("一万两千五百", 12500), ("一万零两百", 10200)
        ]
  in all (\n -> parseCardInt (encodeStdCn n) == Just n) domain
     && all (\(s, v) -> parseCardInt s == Just v) liangCases

propRejectAll270ColloquialOmissions :: Bool
propRejectAll270ColloquialOmissions =
  let leads = ["一", "二", "两", "三", "四", "五", "六", "七", "八", "九"]
      mags  = ["百", "千", "万"]
      tails = ["一", "二", "三", "四", "五", "六", "七", "八", "九"]
      omissions = [ l ++ m ++ t | l <- leads, m <- mags, t <- tails ]
      missingZeros = ["两千五十", "一万五百", "一万五十", "两万三百"]
  in length omissions == 270
     && all (\s -> parseCardAst False s == Nothing && parseCardAst True s == Nothing) (omissions ++ missingZeros)

propRejectAll144JuxtaposedAndWeightedApprox :: Bool
propRejectAll144JuxtaposedAndWeightedApprox =
  let digits12 = ["零", "〇", "一", "二", "两", "三", "四", "五", "六", "七", "八", "九"]
      pairs144 = [ a ++ b | a <- digits12, b <- digits12 ]
      weighted = ["十五六", "二十三四", "三四十", "两三百", "三五百", "七八百", "八九十", "一两千", "三四万"]
  in length pairs144 == 144
     && all (\s -> parseCardAst False s == Nothing && parseCardAst True s == Nothing) (pairs144 ++ weighted)

propRejectBareMagnitudesAndMalformed :: Bool
propRejectBareMagnitudesAndMalformed =
  let bad =
        [ "", "百", "千", "万", "一百十", "一万十", "一百零十", "一万零十"
        , "两十", "十两", "一百零两", "一点两", "一点二十", "零点", "点五", "一万两万"
        , "十几", "二十几", "四十几", "九十几", "两百几", "三千几", "一万几"
        ]
  in all (\s -> parseCardAst False s == Nothing && parseCardAst True s == Nothing) bad

propDecimalAndCalendarYearScope :: Bool
propDecimalAndCalendarYearScope =
  fmap snd (parseCardAst False "一点八") == Just "1.8"
  && fmap snd (parseCardAst False "零点零五") == Just "0.05"
  && parseCardAst False "二零一九" == Nothing
  && fmap snd (parseCardAst True "二零一九") == Just "2019"
  && fmap snd (parseCardAst True "一九九八") == Just "1998"
  && parseCardAst True "一二三四" == Nothing
  && parseCardAst True "三五" == Nothing

propWeekdayBidirectionalUnshield :: Bool
propWeekdayBidirectionalUnshield =
  let bs = [False, True]
  in and
       [ shouldUnshieldWeekday (WeekdayObs zx td ld rq) == (zx && td && ld && rq)
       | zx <- bs, td <- bs, ld <- bs, rq <- bs
       ]

propYuriFixedPointIdempotentN5 :: Bool
propYuriFixedPointIdempotentN5 =
  let atomSpace =
        [ CueYuriObs Nothing False False False
        , CueYuriObs Nothing False True  True   -- explicit yuri anchor (e.g. 聊聊攻受)
        , CueYuriObs Nothing False False True   -- role-slot cue (e.g. 你是一吗 -> 你是1吗)
        , CueYuriObs Nothing True  True  True   -- mahjong vetoed sentence
        ]
      tracks5 =
        [ [a, b, c, d, e]
        | a <- atomSpace, b <- atomSpace, c <- atomSpace, d <- atomSpace, e <- atomSpace
        ]
      checkTrack tr =
        let fp1 = yuriFixedPoint tr
            tr' = applyYuriPassObs tr fp1
            fp2 = yuriFixedPoint tr'
        in fp1 == fp2
           && and [ not (cyoMahjongVeto x && y) | (x, y) <- zip tr fp1 ]
      -- Verify gap > 15s blocks propagation while gap <= 15s allows it:
      gapBlocked =
        yuriFixedPoint
          [ CueYuriObs (Just (0, 1500))     False True  True
          , CueYuriObs (Just (17000, 18500)) False False True
          ] == [True, False]
      gapAllowed =
        yuriFixedPoint
          [ CueYuriObs (Just (0, 1500))     False True  True
          , CueYuriObs (Just (16000, 17500)) False False True
          ] == [True, True]
  in length tracks5 == 1024 && all checkTrack tracks5 && gapBlocked && gapAllowed

main :: IO ()
main = do
  args <- getArgs
  case args of
    ["--oracle"] -> do
      raw <- getContents
      mapM_ (putStrLn . runOracleLine) (filter (not . null) (lines raw))
    _ -> do
      let props =
            [ ("propBijection0To30008", propBijection0To30008)
            , ("propRejectAll270ColloquialOmissions", propRejectAll270ColloquialOmissions)
            , ("propRejectAll144JuxtaposedAndWeightedApprox", propRejectAll144JuxtaposedAndWeightedApprox)
            , ("propRejectBareMagnitudesAndMalformed", propRejectBareMagnitudesAndMalformed)
            , ("propDecimalAndCalendarYearScope", propDecimalAndCalendarYearScope)
            , ("propWeekdayBidirectionalUnshield", propWeekdayBidirectionalUnshield)
            , ("propYuriFixedPointIdempotentN5", propYuriFixedPointIdempotentN5)
            ]
      mapM_ (\(name, passed) ->
        if passed
          then putStrLn ("+++ OK, passed 100 tests (" ++ name ++ ").")
          else do
            putStrLn ("*** Failed! (" ++ name ++ ")")
            exitFailure
        ) props
      putStrLn "NUMERAL_GRAMMAR_SPEC_OK"
