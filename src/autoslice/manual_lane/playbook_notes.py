"""The standing notes step 3's agent is handed with a protocol problem or a draft to check (single-speaker and linked clips alike)."""
UNSUBTITLED_NOTE = ('unsubtitled 里的时间段，识别器有成句的内容，而你的字幕在这段时间没有任何一行。这段话若已并入邻行，'
                    '接收行要用 parts 把它的时间带过去：有 source_words 的用 first_word/last_word；没有词时间的文字'
                    '（外语原声、被识别成怪音串的句子）用 {"text":"…","first_cue":a,"last_cue":b}，a、b 是 bcut 的 cue id，'
                    '含首尾，时间取这些 cue 的整段边界。这段若确实不该出字幕（游戏或软件的简短提示音、倒数、效果音，无词哼唱，'
                    '或前后口播未提及的垫底背景音乐歌声与随口唱现成歌；被观看或点评的视频对白、前景展示歌曲人声或游戏角色有内容的话不在此列，要写成字幕，画面已有自己字幕的由第 4 步去掉），'
                    '在对应行的 reason 里写明它是什么声音，'
                    '并在 final 里加 "not_subtitled":[{"start_s":…,"end_s":…,"sound":"它是什么声音"}]，时间照抄 unsubtitled '
                    '里的那一段。每一段二选一：既没有行带上它的时间、也没写进 not_subtitled 的段会再退回。')
UNFIT_NOTE = ('unfit 里的行排不进字幕版式（why 写了原因）：书名号、「」里的标题在任何地方都不拆，比一行长的标题放不下。'
              '逐句改到放得下：去掉这个标题的书名号照写（标题的字一个不少），或换一种写法；'
              '不许为了放下而丢字、改意思。没改好的行会再退回。')
READ_TIME_NOTE = ('read_too_fast 里的字幕文字相对停留时间异常多，不能仅按字数编造时长，也不要删改定稿文字。'
                  '核对原识别稿、其他识别及词时间；若前后未盖住的是同一句，用 words 和 parts 把有证据的时间带入。'
                  '不能确认时说明证据不足；未解决的行不能静默交稿。')
SEGMENTS_NOTE = ('这些同场录像分段读取失败或无法对齐时钟，其中的 SC/礼物/舰长是未知，不是没有；'
                 '可再请求，或按其余证据判断，不得当作不存在。')
SELF_CHECK_INSTRUCTION = ('交叉核对全部证据；需要时再请求工具，然后修订。附上的 hints 是流水线已算好的逐句机械候选，'
                          '可能有误，由你核对后决定。'
                          '若把初稿中有据的主播自称改成未经证实的近音别称，须核对整词和同场用法，在 self_check 说明新依据；'
                          '只有几个来源重复听成某一个字时，不据此推翻初稿。'
                          '凡命中 readout_candidate 的句，若最终文字与原记录不同，'
                          '须在 self_check 里逐句写明偏离了哪些字、意思是否改变；意思改变的视为听错，改按原记录。')
