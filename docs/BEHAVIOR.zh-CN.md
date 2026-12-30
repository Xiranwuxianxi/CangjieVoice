# 操作规范

[English](BEHAVIOR.md)

它替人操作电脑时必须守的规矩。改代码之前先读一遍；**每条都写着守着它的测试**，违反了测试就通不过。
真机上又出了新问题，先在这里加一条、配上测试，再改代码。`tests/test_behavior.py` 会检查：每条都有测试，写的测试真的存在，中英文两份一致。

## 听

### 1. 说一遍就办
一句话只许说一次。上一件事被叫停，不能连累这一句；认得的软件又说了一遍，就马上再做一次，不去琢磨半天。安静了半天再说一个“对”“停”，也听得见；清一下嗓子、椅子响一声，不当成话；会丢东西的词要是短得听不准，宁可等他再说一遍。
测试：`test_notes.StopFlag.test_a_stop_is_for_the_last_job_only` `test_behavior.InFront.test_same_open_again_is_done_again_not_pondered` `test_short_words.FreshTests.test_hears_a_word_after_a_long_silence` `test_short_words.ShortTests.test_a_short_word_is_taken` `test_short_words.ShortTests.test_noises_are_not` `test_short_words.ShortTests.test_nothing_is_lost_over_so_short_a_sound`

### 2. 自己说的话不算用户说的
喇叭里放出来的声音会被话筒收回来：整句是自己说的就扔掉；前半句是自己的、后半句是用户的，只留后半句。
测试：`test_behavior.OwnVoice.test_its_own_words_are_cut_off` `test_behavior.OwnVoice.test_his_words_stay`

### 3. 不是对它说的，就不出声
旁边人聊天、视频里的声音、半句没头没尾的话，不回应，也不反问“没听清”。放错进来一句，不能靠自己反问把后面的也放进来：闲聊时的反问，只有真像在答那句的才收。没把握的话里点了个谁都不认识的名字，不拿去动屏幕。没把握的话只做看得见、退得回的（翻页、切窗口）；要打字、点击、搜索，要删、挪、改名他的文件，先问一句，他点了头才做。弄不明白的，“没听准”“没找准”“没弄成”也不说出口。旁边刚有人在聊天，“收起来”“关了吧”这种没说是什么的不算；同一件事换个说法也得认得出：先抱怨再吩咐、只说想要的结果、东西说在前头、带着“我、孩子、昨天”，照样算对它说的；两分钟里明白吩咐过它，就听得松一点。差一点没收的，再说一遍就收。他嫌没听见，加一声“我说”再讲的，照后半句办。
测试：`test_converse.TalkTests.test_background_speech_stays_silent` `test_heard.LearnTests.test_noise_never_opens_the_box` `test_background.Door.test_the_five_that_got_in` `test_background.Door.test_background_stays_out` `test_background.Door.test_real_words_still_get_in` `test_background.Quiet.test_a_doubtful_remark_gets_no_reply` `test_background.Quiet.test_a_name_nobody_knows_moves_nothing` `test_careful.Unsure.test_unsure_words_never_type_or_click` `test_careful.Unsure.test_a_nod_does_it_once` `test_careful.Unsure.test_no_or_something_else_leaves_it_alone` `test_careful.Unsure.test_what_can_be_seen_and_undone_is_still_done` `test_careful.Unsure.test_a_clear_order_is_not_held_back` `test_careful.Hush.test_not_catching_it_is_kept_to_itself` `test_careful.Door.test_only_a_score_is_not_enough_when_nobody_was_using_it` `test_careful.Door.test_the_same_words_said_twice_get_in` `test_careful.Door.test_saying_it_again_with_i_said` `test_careful.Door.test_timers_and_sign_ups` `test_careful.Door.test_telling_it_that_was_wrong` `test_careful.Door.test_people_talking_nearby_close_nothing` `test_careful.Door.test_a_clear_order_after_people_talking_still_works` `test_gate.Says.test_other_ways_of_saying_it` `test_gate.Says.test_talk_that_sounds_like_an_order` `test_gate.Table.test_four_cells` `test_gate.Says.test_a_half_heard_line_brings_nothing_in` `test_asked.NotSure.test_files_are_asked_first`

### 4. 接着上一步想
打开或新建了记事本，接着说的就是要记的内容；“放到前面来”说的就是刚打开的那个。不用他每次交代要干什么。

## 做
测试：`test_notes.Turns.test_open_then_talk` `test_behavior.InFront.test_bring_it_forward_means_what_was_just_opened`

### 5. 打开了，就是他看得见
窗口要到最前面、真的露出来才算打开。没到前面就照实说，不许说“打开了”。
测试：`test_behavior.InFront.test_open_means_he_can_see_it` `test_behavior.InFront.test_mac_raises_the_window_itself`

### 6. 只做他要的，不多做一步
说“看、打开、切到”，就点开给他看，不许打字，更不许按回车发出去。做到了就停。
测试：`test_behavior.OnlyLook.test_looking_never_types_or_sends` `test_page.RunTests.test_opening_what_he_said_ends_there`

### 7. 打进去的字，一个不多一个不少
没经输入法改过，没有多出来的编号，没有打两遍；掉了字要补上，补不上就说。
测试：`test_behavior.OnlyLook.test_a_quoted_number_is_a_place_not_text` `test_finder.TypedTextArrives.test_pushed_until_complete` `test_finder.TypedTextArrives.test_missing_letters_are_reported`

### 8. 没看准，不动手
目标窗口还没到最前面，不打字；画面变了，不照着旧位置点；同一个没反应的地方，不点第二次。倒数几秒的工夫、打完字到按回车之间，最前面换成了别的软件、别的窗口，就不按，重新看；没做成的不说做成了。标题上只是未读条数变了，不算换。画面一直在变，连着三次对不上，就不做，说一句；不照着旧位置碰运气（要点的本来就是正放着的视频，不算变）。
测试：`test_finder.Honest.test_does_not_type_blind_after_opening` `test_desktop.TestRunner.test_same_dead_spot_is_clicked_only_once` `test_guard.FrontTests.test_enter_stays_out_of_what_jumped_in_front` `test_guard.FrontTests.test_also_between_the_words_and_the_enter` `test_guard.FrontTests.test_a_count_in_the_title_is_not_another_window` `test_guard.RestlessTests.test_a_page_that_keeps_changing_is_not_clicked` `test_guard.RestlessTests.test_typing_is_not_let_through_the_third_time_either` `test_guard.RestlessTests.test_a_playing_video_can_still_be_clicked`

### 9. 消息只发一次，只发给对的人
收信人对不上就不打字；已经发出去的，不再发第二遍。他没说要发、要回、要问谁，却在聊天窗口里打了字要按回车的，先问一句；“给观众讲明白”“讲故事”不是叫它发消息。问了“要把……发出去吗”，他答“对”的时候，窗口、人、框里的字有一样跟问的时候不同，就不发，说清是哪样变了。真叫它发的，不多问。
没叫发就不发：他说了“先别发”“写好就行”“我看一眼再说”，三个系统都只写好放着，这几个字也不写进去；分不清是不是正文的，留着不发，说一声。写好以后，“发吧”先核对还是不是那个人、那段字；“删掉”只清自己写的。光说“可以”“就这样”“算了”“不用了”，也许是在答旁边的人：先问一句，答“对”才发、才清。眼前是网页、文档、别的聊天，“发出去”说的是那边的，草稿不动。一次说了两个人，先问发给哪个；说“发给小雨”而草稿不是写给小雨的、没记下写给谁的，都不发。
每次发都倒数：字早就写在框里的、问过一句他答“对”的，也一样。倒数的时候说“别发”“等一下”“我再看看”“不行”“错了”“换个人”马上停，宁可多停；不管哪条路，倒数完都再核对一遍，人和字变了、看不清开着的是谁，就不按。
测试：`test_chat.SendTests.test_right_person_once` `test_chat.SendTests.test_wrong_chat_types_nothing` `test_app_steps.SendOnceTests.test_never_sent_twice` `test_send_words.PhraseTests.test_whole_sentences` `test_send_words.PhraseTests.test_what_he_says_next` `test_send_words.PhraseTests.test_stop_words` `test_send_words.DraftTests.test_another_person_is_open` `test_send_words.CountdownTests.test_he_edits_the_words` `test_send_words.DraftTests.test_words_for_someone_beside_him` `test_send_words.DraftTests.test_in_front_of_something_else` `test_send_words.DraftTests.test_send_it_to_whom` `test_send_words.DraftTests.test_not_about_the_message` `test_send_words.ManyTests.test_two_people` `test_send_words.CountdownTests.test_said_again_counts_again` `test_send_words.CountdownTests.test_the_check_never_came` `test_send_words.CountdownTests.test_any_doubt_stops` `test_send_words.ModelTests.test_yes_to_the_models_question` `test_send_words.PhraseTests.test_a_strangers_sentences_never_go_out` `test_send_words.ModelTests.test_told_not_to_send` `test_send_words.ModelTests.test_any_way_of_saying_wait` `test_send_words.MailTests.test_not_yet_then_send` `test_real_use.SendOnlyWhenTold.test_not_told_to_send_is_asked` `test_real_use.SendOnlyWhenTold.test_told_to_send_just_sends` `test_real_use.SendOnlyWhenTold.test_explaining_is_not_a_message` `test_asked.StillThere.test_yes_still_counts_down` `test_asked.StillThere.test_someone_else_or_other_words`

### 10. 不毁用户的东西
不往他原有的文件里乱写，不全选覆盖，没让存就不存；没发出去的草稿不动。他没说要关、要删，点叉、按快捷键（⌘W、⌘Q、Alt+F4、删除键）都算，一样不许；这次自己打开的可以关。整理、移动、改名、删除一批文件，动一个记一个：有一个动不了，别的接着弄，说清挪了几个、哪个没动、为什么；说“撤销”，回来的就是这一次动过的，不是更早那一次。改名、移动从不盖掉已有的：分大小写的盘上 a.txt 和 A.txt 是两个文件，也算已经有了。
测试：`test_finder.KeepUserFiles.test_never_wipes_or_overwrites` `test_chat.SendTests.test_draft_is_left_alone` `test_background.Shut.test_keys_count_as_closing` `test_background.Shut.test_what_it_opened_itself_may_be_closed` `test_background.Shut.test_when_he_asked_it_still_works` `test_jobs.HalfWay.test_tidy` `test_jobs.HalfWay.test_move` `test_jobs.HalfWay.test_trash` `test_jobs.HalfWay.test_nothing_moved_leaves_nothing_behind` `test_jobs.HalfWay.test_undo_that_gets_stuck_can_be_said_again` `test_jobs.HalfWay.test_other_disk_never_two_copies_never_none` `test_jobs.Files.test_only_the_case_changes`

### 11. 收不回来的，先问一句
关机、清空回收站、强制结束、断网，问过才做。不吭声不算答应。付钱、转账、删除、清空、注销、卸载这些按钮，点之前倒数几秒、再核对一次他是不是真要；按钮上带着金额、数量、括号、图标，两个动作连着写（“退出并删除”），点了名删的是什么（“删除联系人”），都一样认；同一个按钮里隔开写的几段字合起来认。“支付方式”“已删除”“清空搜索框”“删除空行”这些不倒数，照样马上点。关窗口、退软件、删除、清空、发出去的吩咐，说得清清楚楚就直接办；声音不像在用的人、电脑正放着别的声音（只是听歌的、要关的就是在响的那个，不算）、“关”“删”这个字没听准、旁边刚在聊天、听着拿不太准是不是对它说的、是从长句里抠出来的，占一样就先问一句短的：“要关掉微信吗？”。答“对”“关吧”就办，答“不”就不动，不答也不动；点头之前眼前换了窗口、选中的换了文件，也不动，说一声；忙的时候排着两句，哪句没听准就问哪句；倒数完做成了就说做成了；问完旁边又聊起来了，光一声“对”不算。叫着它名字说的，听清了就办。收起、切换这类弄得回来的不问；做错了，紧接着说一声“撤回”“弄回来”就回到原样。
要发送、删除、付款，名字又是它改过字的（不是听到什么写什么），先问是哪个：眼前有两个像的，两个都念出来让他挑；挑一次只管这一次。没改过字的、只是打开看看的，不多问。U 盘、网络盘没有回收站，太大的（一个太大，或者几个加起来太大）放不进回收站，删了就真没了：先说清“没有回收站，删了找不回来”，他答应了才删；不吭声、说算了、答应的时候选中的已经换了，都不删，也绝不说成“放进回收站了”。
测试：`test_everyday.BrainTests.test_pc_jobs_ask_before_what_cannot_be_undone` `test_live.AskTests.test_silence_is_not_a_yes` `test_heard.WhichNameTests.test_both_names_are_offered_and_the_answer_is_used` `test_heard.WhichNameTests.test_an_unclear_answer_is_asked_again` `test_heard.WhichNameTests.test_nothing_extra_is_asked` `test_live.HoldTests.test_an_uncertain_name_stops_it` `test_guard.NameTests.test_every_name_on_the_list` `test_guard.WholeTests.test_the_amount_belongs_to_the_button` `test_guard.PressTests.test_more_words_on_it_do_not_open_the_gate` `test_guard.PressTests.test_an_ordinary_button_still_goes_at_once` `test_careful.Words.test_what_loses_something_gets_a_short_question` `test_careful.Words.test_clear_orders_are_plain` `test_careful.Words.test_nods` `test_careful.Heard.test_a_clear_order_goes_straight_through` `test_careful.Heard.test_no_name_for_it_is_fine_while_he_is_using_it` `test_careful.Heard.test_right_after_people_talking_it_asks` `test_careful.Heard.test_with_the_computer_playing_it_asks` `test_careful.Sounds.test_songs_do_not_count` `test_careful.Leaving.test_plainly_told_it_leaves` `test_careful.Leaving.test_when_in_doubt_it_asks_first` `test_heard.WhichNameTests.test_something_odd_and_an_uncertain_name_is_one_question` `test_heard.WhichNameTests.test_a_nod_does_not_lose_the_uncertain_name` `test_careful.Heard.test_a_verb_it_did_not_catch_asks` `test_careful.Heard.test_only_a_verb_heard_badly_counts` `test_careful.Heard.test_a_nod_lost_in_other_talk_does_not_count` `test_careful.Asked.test_asks_then_does_it_on_a_nod` `test_careful.Asked.test_nothing_wrong_nothing_asked` `test_careful.Asked.test_a_doubtful_one_is_not_slipped_into_the_job_at_hand` `test_careful.Undo.test_window_moves_come_back` `test_careful.Undo.test_only_right_after` `test_jobs.NoBin.test_asks_first_and_says_it_is_for_good` `test_jobs.NoBin.test_a_failed_undo_can_be_tried_again` `test_jobs.NoBin.test_nothing_goes_without_a_yes` `test_jobs.NoBin.test_through_the_brain` `test_jobs.NoBin.test_too_big_for_the_bin` `test_jobs.NoBin.test_each_fits_but_not_all_together` `test_jobs.NoBin.test_with_a_bin_nothing_changes` `test_gate.Says.test_unsure_and_costly_is_asked_first` `test_asked.CountedDown.test_send` `test_asked.CountedDown.test_pay_and_delete` `test_asked.StillThere.test_the_window_changed` `test_asked.StillThere.test_the_same_window_is_closed` `test_asked.StillThere.test_the_chosen_files_changed` `test_asked.NotSure.test_closing_is_asked_not_broken` `test_asked.TwoInTheQueue.test_each_keeps_its_own` `test_asked.TwoInTheQueue.test_put_in_with_its_own`

### 12. 密码、付款、验证码，人来
看到就停下，说清楚轮到他了。他嘴上带出来的密码、验证码、卡号、证件号不留底：对话记录、操作记录、日志里都抹成“…”，说到一半停下再说的也算；“密码忘了怎么办”这种没带出内容的，一个字不动。替他打进去的字，操作记录里只写头两个字和字数；他定过记录留几天的，操作记录跟对话记录一起到期清掉。记录文件夹只有他自己的账户能看。存着的模型密钥只发给存它时的那一家：接口地址换了主机、换了端口、从 https 退回 http，或者对方叫它转去别处，都不带过去，请他重新填；同一家只改路径的照用。设置页不让别的网页套进框里骗他点。云端语音识别的密钥也一样。
测试：`test_desktop.TestProtocol.test_element_table_masks_sensitive` `test_phase_b.TestClickElement.test_retry_by_id_and_sensitive_id_refused` `test_live.AllNextTests.test_stops_where_he_has_to_decide` `test_key_stays_home.Saved.test_checking_another_address_never_carries_the_saved_key` `test_key_stays_home.Saved.test_saving_another_address_does_not_carry_it_either` `test_key_stays_home.Saved.test_the_same_house_still_uses_it` `test_key_stays_home.Elsewhere.test_the_key_does_not_follow_a_redirect_to_someone_else` `test_nothing_left_behind.Words.test_what_he_says_out_loud_is_wiped` `test_nothing_left_behind.Words.test_plain_talk_is_left_alone` `test_nothing_left_behind.Words.test_a_pause_in_the_middle` `test_nothing_left_behind.Files.test_the_conversation_record` `test_nothing_left_behind.Files.test_the_operation_record` `test_nothing_left_behind.Files.test_the_log` `test_nothing_left_behind.Files.test_what_was_typed_is_only_counted` `test_nothing_left_behind.Files.test_the_operation_record_goes_when_he_set_the_days` `test_nothing_left_behind.Files.test_other_users_of_this_computer_cannot_read_them` `test_settings_and_smart_ack.TestSettingsHttp.test_no_other_page_can_put_it_in_a_frame` `test_key_stays_home.Elsewhere.test_cloud_speech_does_not_follow_either`

### 13. 他在用鼠标，就让他先用
他动鼠标、敲键盘时先等着，不跟他抢。
测试：`test_live.YieldTests.test_waits_while_he_uses_the_mouse`

### 14. 说停就停
不管正在说话还是正在动手，听到“停”马上停。发送、删除、付款前倒数的那几秒，说“不发了”和打字“不发了”一样，当场停，不用等模型认。
测试：`test_finder.FakeConfigBrain.test_halt_stops_the_run` `test_barge_in.HeardTests.test_understood_words_stop_it` `test_live.SayStopTests.test_typing_it_counts_the_same` `test_live.HaltTests.test_these_words_stop_it_without_asking_the_model`

### 15. 快捷键只按该按的
每个键、每次点击都写明带着哪些修饰键，上一次按的不许带到下一次。

## 说
测试：`test_notes.Keys.test_every_event_says_which_modifiers_are_held`

### 16. 做成了才说做成了
没做成就说没做成、卡在哪。什么都没做，不许说“好了”。
测试：`test_finder.Honest.test_nothing_done_cannot_claim_success` `test_office.RunnerOfficeTests.test_not_verified_is_not_claimed` `test_chat.SendTests.test_not_sent_is_not_called_sent`

### 17. 问它干了什么，照实说
“在干什么”“你为什么要输入两次”：把真做过的几步说出来，多做了就认错，不编、不装没听见。
测试：`test_behavior.Honest.test_says_what_it_really_did` `test_behavior.Honest.test_other_questions_are_not_about_it`

### 18. 名字没听准，问一句具体的
有两个都像，就把候选说出来；答过一次就记住，下次不再问。
测试：`test_finder.Searching.test_two_same_names_are_asked_and_answered` `test_heard.LearnTests.test_known_name_is_not_asked_again`

### 19. 他一开口，它就闭嘴
正说着话被插话，先停下来听。正在动手时他又说了一句，不一定要停，先弄清是哪种：喊停、说做错了，马上停，应一声再去查错在哪；给手上这件事补一句的，并进去接着办；另外一件事，应一声“弄完这个就去”，手上的不停，办完一件件接着办。本机拿不准就问模型；模型没回话，当成另外一件事排着，绝不把手上的扔了，也不把他的话弄丢。

## 相处
测试：`test_barge_in.HushTests.test_quiet_at_once_then_stops_for_real` `test_barge_in.YieldTests.test_waits_until_you_finish` `test_interject.Midway.test_plain_stop_words_need_no_model` `test_interject.Midway.test_a_stray_no_does_not_stop_it` `test_interject.Midway.test_a_correction_stops_it_and_it_looks_for_the_mistake` `test_interject.Midway.test_a_detail_goes_into_the_job_in_hand` `test_interject.Midway.test_another_job_waits_its_turn_and_is_acknowledged` `test_interject.Midway.test_no_answer_means_wait_never_stop_never_lose` `test_interject.Apart.test_several_things_said_in_a_row_are_done_one_by_one`

### 20. 听到的和准备做的分开
悬浮窗上“听到……”是原话，“准备……”是接下来要做的，做之前先显示。只是听得见、还不能动手（没给权限、没接模型、没有程序接活）时，直说差什么，不许只写“在听”。
测试：`test_manners.Before.test_announced_before_it_happens` `test_manners.Hearing.test_says_when_it_hears_but_cannot_act`

### 21. 要动他手上的东西，先吱一声
切窗口、改眼前的内容、关窗口之前，悬浮窗上提一句。只是提示，不弹确认。
测试：`test_manners.Before.test_says_when_it_touches_what_he_is_doing`

### 22. 纠错只改错的那处
“不是王伟，是王威”：换掉收信人，别的一个字不动，不用他整句重说。已经发出去的照实说，再发要问。两个词听着一样，请他打字。改时间就是换掉刚定的，不是多定一个。
测试：`test_manners.Fixing.test_only_the_wrong_part_changes` `test_manners.Fixing.test_the_rest_of_the_message_is_kept` `test_manners.Fixing.test_already_sent_is_said_and_asked` `test_manners.Fixing.test_same_sound_asks_him_to_write_it` `test_manners.Fixing.test_a_changed_time_replaces_the_reminder` `test_manners.Fixing.test_other_talk_is_not_a_correction`

### 23. 拿不准，把候选摆出来
有几个都像、或者没找到但有像的，就把名字列出来让他点一下或说一声；答完接着办原来那件，不用重说。
测试：`test_manners.Choosing.test_not_found_offers_what_is_near` `test_manners.Choosing.test_answer_goes_back_into_the_whole_sentence` `test_manners.Choosing.test_none_of_them_keeps_the_task` `test_manners.Choosing.test_buttons_match_the_question` `test_manners.Choosing.test_something_else_is_not_an_answer`

### 24. 反复不成就停手
同一件事做了三次还不对，就停下，说清卡在哪，给他自己点、打字、再试三条路。
测试：`test_manners.GivingUp.test_stops_after_three_and_says_where`

### 25. 收尾说清是哪一种
完成、部分完成、已停止、需要你处理、没做成，只能是其中一种，不许一句含糊的“好了”。
测试：`test_manners.Endings.test_each_ending_has_its_own_name`

### 26. 停下不等于撤销
“停止当前”停的是正在说的和正在做的；停下后说清做到哪了、什么留着，能撤的提醒他说“撤销”。“撤销删除”“撤销移动”“撤销整理”“撤销改名”说了是哪一种，就撤那一种最近的一次；那不是最近一件时，说清撤了什么、后来的没动。没说是哪一种，撤最近一件。没进回收站的，直说找不回来，不拿别的顶替。
测试：`test_manners.Endings.test_stopping_says_what_is_kept` `test_manners.Endings.test_nothing_done_yet_is_said_so` `test_manners.Window.test_stop_says_what_it_stopped` `test_jobs.WhichUndo.test_the_kind_he_named` `test_jobs.WhichUndo.test_without_a_kind_it_is_the_last_one` `test_jobs.WhichUndo.test_none_of_that_kind` `test_jobs.WhichUndo.test_gone_for_good_is_said_and_nothing_else_comes_back`

### 27. 按钮和打字，失败了要出声
打的字等服务接住了才清空，没接住就留着并说原因；按钮没生效要说；模式以服务确认的为准，没切成就还显示原来的。
测试：`test_manners.Window.test_typed_words_survive_a_failure` `test_manners.Window.test_a_button_that_failed_says_so` `test_manners.Window.test_mode_changes_only_when_the_service_says_so`

### 28. 不挡路，不乱弹
鼠标在圆环上满 1 秒就展开，不用点，手在动、它正在忙都一样；只是路过、正拖着它，不展开。刚按 × 收起来，鼠标挪开过再放上来才展开。可以固定成一直展开。收着的时候只有圆环那么大，拉不大，旁边空的地方不算。
测试：`test_manners.Window.test_opens_after_a_second_on_it_whatever_else_goes_on` `test_manners.Window.test_no_way_to_turn_hovering_off_by_accident` `test_manners.Window.test_the_folded_ring_never_stays_stretched`

### 29. 第一次用，先做成一件
不先摆一堆设置：一次只显示一步。要他去别处点的，点完引导自己回到最前面、接着下一步，不让他找窗口；该重开就自己重开。手上没有密钥也能进：点“先不接”，开软件、调音量、摆窗口、定提醒这些照样能用，以后不天天来催；要用模型的事，说清去哪接。接上的密钥当场就算数，不管语音模型那会儿下没下完。准备好了带着他说几句，真听到、真做成了才打勾。一打开就有窗口，不让人对着空桌面等；安装窗口也不藏在别的窗口后面。引导开着时，小圆环收着，不挡它。语音模型自己下好，不让他选、不让他点：一个地址不行自己换下一个，核对不上的文件绝不用；都不行了才说一句，接着试，这时也让他自己定从哪儿下（只有官方和国内镜像这几个）。新的没下好、没核对过，旧的照用。没麦克风、放错地方，也直说。卸载时先问，不说要删，设置就留着。来路不明的网站证书一律不认。
测试：`test_mac_and_attention.OneGoTests.test_goes_through_all_three_then_restarts_by_itself` `test_guide_page.TickTests.test_what_does_not` `test_manners.FirstUse.test_the_guide_already_had_him_try` `test_install.DownloadTests.test_every_reason_is_said_in_plain_words` `test_install.DownloadTests.test_it_tries_again_by_itself` `test_install.MirrorTests.test_official_blocked` `test_install.MirrorTests.test_a_wrong_file_is_never_used` `test_install.MirrorTests.test_nothing_is_said_until_it_has_failed_for_a_while` `test_install.MirrorTests.test_the_old_model_works_until_the_new_one_is_complete_and_checked` `test_install.WhereItIsTests.test_the_page_can_say_all_of_it` `test_install.StartingPageTests.test_it_stands_alone` `test_install.WindowsInstallerTests.test_settings_go_only_when_someone_says_yes` `test_install.CertificateTests.test_a_self_made_certificate_is_refused` `test_install.CertificateTests.test_without_the_library_checking_stays_on` `test_install.WhereItIsTests.test_no_key_yet_still_gets_in` `test_install.WhereItIsTests.test_when_nothing_comes_he_can_pick_the_address_right_there` `test_mac_and_attention.GuideCostTests.test_pages_move_over_to_the_real_service` `test_direct_fast_mode.TestRequestedFastFixes.test_no_key_is_said_even_after_something_was_done` `test_install.WindowsInstallerTests.test_it_does_not_open_behind_the_browser` `test_mac_and_attention.OneGoTests.test_the_small_window_stays_folded_while_the_guide_is_open`

### 30. 派出去的 agent，管得住才派
不能运行命令，写不出给它的文件夹，不带插件；看见它要运行命令，马上停掉。已有的文件夹先问一句，而且不给它上网。
测试：`test_agents.Held.test_no_commands_no_plugins` `test_steward.Safe.test_running_a_command_is_stopped` `test_steward.Safe.test_existing_folder_is_asked_first_and_kept_offline`

### 31. 派活说一句，汇报也说一句
派完马上能接着聊；几个一起干的，都完了才说一次；他指着刚才聊的东西说“这两种”，要把前面的话一起交代过去。没弄成就说为什么。
测试：`test_steward.Hand.test_two_at_once` `test_steward.Hand.test_what_was_just_said_goes_along` `test_steward.Watch.test_why_it_failed`

### 32. 说的是另一件事，就不算答应
问他“要关机吗”，他说“重启”，不是答应关机；他抱怨“输入法怎么切换”，不是要打这几个字。拿不准就再问，不能办成另一件。等他答的只有最近问的那一个：又问了新的、他答了“不”、说了别的事，前面的都作废，再说“好”也不办。框里有一条写好没发的，问的是“要清空吗”，他说“可以”是清空，不是发；他说“发吧”，先问是不是要发那条。问“都挪到图片吗”，他说“放到文档”，就放到文档。
测试：`test_spoken.Paper.test_everyday_phrases_on_both_computers` `test_asked.OnlyTheLast.test_a_draft_does_not_take_the_answer` `test_asked.OnlyTheLast.test_send_it_is_asked_when_the_question_was_something_else` `test_asked.OnlyTheLast.test_the_drafts_own_question_is_one_of_them` `test_asked.OnlyTheLast.test_any_question_counts` `test_asked.OnlyTheLast.test_no_then_ok_does_nothing` `test_asked.OnlyTheLast.test_only_one_is_ever_waiting` `test_asked.OnlyTheLast.test_news_waits_for_the_answer` `test_asked.SameThing.test_another_action_is_not_a_yes` `test_asked.SameThing.test_the_usual_yes_still_works` `test_asked.SameThing.test_a_yes_in_his_own_words` `test_asked.SameThing.test_quit_itself` `test_asked.SameThing.test_somewhere_else` `test_asked.Pairs.test_all`

### 33. 刚用过它，接着说就接
刚办完一件事，下一句算数、问日子、调音量，不用再叫一声。隔久了，这些话多半是问旁边的人，就不接。
测试：`test_spoken.Door.test_real_commands_get_in` `test_spoken.Door.test_people_nearby_stay_out`

### 34. 听清了的不改
只有自己没把握、又跟刚聊过的、屏幕上的词同音，才换过去。声调不一样的多半是另一个名字（“张倩”和“张谦”），要没把握得多才换。听清楚的字，再像也不动。他自己登记、教过的名字除外。
两个像的名字都在屏幕上时，写出来是哪个就是哪个，不拿另一个去换，教过的同音名字也不拿来换（专门教过“写成这样就是那个”的照旧换）；两个都没写对，才挑音和声调更近的那个。
测试：`test_asr_context.Settle.test_unsure_and_same_sound` `test_asr_context.Settle.test_another_tone_is_another_name` `test_asr_context.Settle.test_heard_clearly_stays` `test_asr_accuracy.HomophoneTests.test_heard_clearly_stays_through_the_whole_chain` `test_heard.ServerTests.test_screen_name_never_replaces_finished_text` `test_asr_context.Settle.test_a_name_written_out_is_never_swapped_for_another` `test_asr_accuracy.NameTests.test_a_name_on_screen_is_itself` `test_heard.ServerTests.test_another_name_on_screen_is_not_the_taught_one` `test_understanding.PhoneticTests.test_a_name_on_screen_is_not_respelled_as_its_twin`

### 35. 坏了说原因，能好就自己好
麦克风拔了、网断了、额度用完了，要说清是哪一样；插回来、连上了，自己接着干，不用他重开。带降噪的麦克风没人说话时一点声音都不给，听到过声音的，不能停几秒就说它坏了。设置文件坏了，密钥不能丢。记忆、提醒、设置、常做的事、用量，存着的文件一时读不出来（被占着、没权限）不当成空的：等一下再试，还不行就不写，直说这会儿没改成；内容坏了先留一份在旁边再写新的；几个进程一起写，谁写的都在。
测试：`test_sturdy.Causes.test_says_what_is_really_wrong` `test_sturdy.Sound.test_unplugged_microphone_is_said_and_comes_back` `test_sturdy.Sound.test_a_quiet_room_is_not_a_broken_microphone` `test_sturdy.Files.test_a_damaged_settings_file_does_not_lose_the_key` `test_kept.MemoryFile.test_unreadable_is_not_empty` `test_kept.MemoryFile.test_a_damaged_file_is_kept_aside_and_the_copy_survives` `test_kept.MemoryFile.test_two_processes_lose_nothing` `test_kept.MemoryFile.test_the_brain_says_so_and_does_not_claim_it` `test_kept.ReminderFile.test_unreadable_is_not_empty` `test_kept.ReminderFile.test_a_damaged_file_is_kept_aside` `test_kept.SettingsFile.test_unreadable_does_not_wipe_the_key` `test_kept.SettingsFile.test_a_damaged_file_is_kept_aside` `test_kept.SettingsFile.test_what_another_process_changed_stays`

### 36. 退出只关自己
它退出、更新的时候，用语音打开的窗口都留着；派出去的 agent 跟着停，不在后台接着花额度。他叫它“把自己关掉”“你先把自己关一下”，它就退出；“把自己的窗口关掉”“把自己关在房间里”说的不是它。刚替他全屏过，只说“退出”就是退出全屏。
测试：`test_cross_platform.MainRsTest.test_kill_per_platform` `test_real_use.QuitItself.test_told_to_close_itself` `test_real_use.QuitItself.test_other_things_closing` `test_real_use.OutOfFullScreen.test_just_out_leaves_full_screen` `test_real_use.OutOfFullScreen.test_only_when_it_made_it_full`

### 37. 切桌面，切到了才算
数得出有几个桌面就数着切，切完核对真的换了没有；到头了直说那边没有了，不许说“到了”。刚切完，“再往左”“切回来”说的就是桌面；没切过，“切回来”就直说没得回，不动。
测试：`test_short.Desks.test_counts_and_checks` `test_short.Desks.test_at_the_edge_it_says_so` `test_short.Desks.test_nothing_to_go_back_to`

### 38. 只念名字就够了
眼前的按钮、标题、标签页，开着的窗口，装着的软件，认识的网站，设置里的某一页：念出名字就是要它，不用说“点击”。好几处同名，不乱点。删除、发送、确认、退出登录、付款这类收不回来的，光念名字不点。是软件的名字就开那个软件，不拿碰巧音近的网页标题顶替。
测试：`test_short.Names.test_just_the_name_is_enough` `test_short.Names.test_heavy_buttons_need_a_verb` `test_short.Names.test_an_app_beats_a_title_that_happens_to_sound_alike`

### 39. 没听懂，先问模型，再问他
本机规则不认得的短句，先请模型翻成一句明白的口令，再由本机去办；模型也拿不准才问他。他没说关、删、发送、付款，模型不许替他加上；他说了做什么、对谁做，模型也不许换。试了十几秒一步都没做成，就停下来问他一句好接的；有进展的长活不掐。翻成“打开、点击、切到”某样东西时，那个名字得是他话里提到的：字一样、读音像、中英文对得上都算；“用我这个”没说是哪个，就看着屏幕办，不替他挑一个点。
测试：`test_short.Meaning.test_model_first_then_local` `test_short.Meaning.test_never_puts_a_risky_word_in_his_mouth` `test_short.NotGettingAnywhere.test_a_bare_question_reaches_him` `test_short.NotGettingAnywhere.test_stops_and_asks_when_nothing_works` `test_short.NotGettingAnywhere.test_a_long_job_that_moves_on_is_not_cut` `test_named_things.Rewording.test_the_verb_and_the_name_stay` `test_real_use.NamesHeSaid.test_the_model_cannot_pick_a_name_for_him` `test_real_use.NamesHeSaid.test_what_he_did_mention_goes_through` `test_real_use.NamesHeSaid.test_a_made_up_name_is_never_clicked`

### 40. 差权限就直说
Mac 上没开“辅助功能”权限，按键和点击都会被系统拦住：说清差的是它、在哪里打开，不一遍遍试。
测试：`test_short.Access.test_says_permission_is_missing`

### 41. 点了名，就只动那一个
说退出、打开、弹出、点击某个软件，动的就是它，做的就是那件事，绝不拿眼前的窗口顶替。没退就说没退；开着的是安装盘里的旧版，先说清楚，答应了才换；两张盘同名，问弹哪张。一句话没说“都、全部、几个、一直”，就只关一个窗口或标签页（点了几个名字算几个），再要关先问；头一下没关掉，换个办法关的还是同一个，不用问。
测试：`test_named_things.Quit.test_an_app_without_a_window_is_quit_by_name` `test_named_things.Quit.test_saying_it_is_quitting_is_not_quitting` `test_named_things.Rewording.test_his_own_window_stays_open` `test_named_things.Open.test_a_copy_from_the_installer_disk_is_said_and_offered` `test_named_things.Open.test_swapping_quits_first_and_tells_the_truth` `test_named_things.Eject.test_two_alike_are_asked_about` `test_named_things.Eject.test_a_disk_in_use_says_by_what` `test_named_things.Click.test_opening_is_not_clicking` `test_real_use.CloseOne.test_one_means_one` `test_real_use.CloseOne.test_many_means_many` `test_real_use.CloseOne.test_yes_closes_the_one_it_asked_about`

### 42. 眼前是什么，才能做什么
“清空”“全部删除”只在输入框里做；邮件、相册、整篇文档里说，删掉的是真东西，本机规则不碰。“保存”“下一个”“暂停”也先看眼前是不是能存、能换、在放的东西；没做就不说做了，Linux 上打不开的软件不说打开了。
测试：`test_ordinary.Destroys.test_clear_all_only_in_an_input_box` `test_ordinary.Destroys.test_clearing_a_page_is_not_clearing_a_box` `test_ordinary.Destroys.test_deleting_a_line_is_for_text` `test_ordinary.Claims.test_saved_only_where_something_is_saved` `test_ordinary.Claims.test_linux_does_not_say_opened_for_a_missing_app` `test_ordinary.WrongThing.test_next_is_not_tab_everywhere` `test_ordinary.WrongThing.test_video_keys_only_on_a_video`

### 43. 花了多少 token，照实说
数从服务商的回话里来；没给的单独估、标明是估的，估不出就说不知道，绝不混在一起。只记数，不记话。没填单价就不谈钱；派给别的 agent 的活没算进去，要说明白。只有问的是它自己花了多少才答，问“一个 token 多少钱”这类照常去聊。
测试：`test_usage.Counting.test_an_estimate_is_never_mixed_into_the_real_numbers` `test_usage.Counting.test_a_picture_nobody_counted_is_unknown_not_guessed` `test_usage.Counting.test_money_only_with_his_own_price` `test_usage.Keeping.test_no_words_and_no_key_on_disk` `test_usage.Asking.test_ordinary_questions_are_left_alone` `test_usage.Page.test_the_page_says_what_is_not_included`

### 44. 电脑放的声音，不是人说的
放着视频，里面的话不算数；人盖着视频说，照样要听见。拿电脑正在放的声音来对照，只在收音开着时拿，不存、不上传，关得掉。拿不准是不是人，就当是人。Mac 上用户自己打开才用，只在那时让系统问一次；没允许就跟没开一样，并照实说。
测试：`test_loopback.VideoTests.test_video_goes_and_the_person_stays` `test_loopback.VideoTests.test_someone_talks_while_the_computer_plays_into_headphones` `test_loopback.ServiceTests.test_playback_goes_no_further` `test_loopback.ServiceTests.test_a_person_goes_on` `test_loopback.ServiceTests.test_follows_the_microphone_and_can_be_turned_off` `test_loopback.CaptureTests.test_only_while_listening_and_nothing_is_left` `test_loopback.MacTests.test_records_only_while_something_else_plays` `test_loopback.MacTests.test_no_permission_means_nothing_happens` `test_loopback.ServiceTests.test_a_mac_asks_once_when_switched_on`

### 45. 装这个，不等于全都装
“安装这个播放器，捆绑的都别装”是两件事：要的照装，不要的不碰，按“安装”之前先核对勾都去掉了。只说“别装”“先别装，我看看”，就是不装。
测试：`test_spot.CartTests.test_each_clause_counts_on_its_own` `test_spot.CartTests.test_what_he_left_out_stays_out` `test_spot.CartTests.test_ticks_are_checked_before_a_bundle_is_installed`

### 46. 不来回点
「加入」已经变成「移除」，就是加上了，别忘了又点回去；点成了就不能又告诉模型没点成。点上、取消、又要点上，照这样永远办不完：先想清楚再点，再犯就停下来问他一句，不闷着花几十秒。一直点“下一步”、加五份、他自己说了来回点几遍的，照做到底。他要两件，手上只点上了一件，就不能说都好了。
测试：`test_circles.Stops.test_on_off_on_again_is_told_to_think_then_asked` `test_circles.Stops.test_thinking_it_over_still_gets_it_done` `test_circles.Stops.test_a_button_whose_word_turned_is_not_undone_by_mistake` `test_circles.Stops.test_he_may_still_take_it_back` `test_circles.Stops.test_two_asked_one_done_is_not_done` `test_circles.Stops.test_enough_or_not_counted_is_believed` `test_circles.LetsThrough.test_next_many_times` `test_circles.LetsThrough.test_only_the_page_number_far_away_changes` `test_circles.LetsThrough.test_adding_five` `test_circles.LetsThrough.test_he_asked_for_back_and_forth`

### 47. 认得是谁，拿不准就照旧
没人登记声音时，跟没有这个功能一样。登记只要说一句“记住我的声音，我是谁”，或在设置页念三句；认声音的模型这时才自己下，没下好之前跟没登记一样。登记过以后，只拦明明白白不该听的：没登记过的、说的不算数的人，又没叫它名字。拿不准是谁就照原来的办；万一把他当成了外人，再说一遍就算。谁都不会被关在外面：“停”、叫它名字、打字、点按钮，谁来都行。以后边用边学，只收跟登记那几句非常像的，学来的不拿来当标准，外人的声音没法一点一点混进来。声纹只存本机，不进日志，删掉就马上没了。它只用来不理视频和旁人，不是锁：放录音能骗过它，不能拿来代替动手前的核对。
测试：`test_voices.Off.test_nobody_enrolled_changes_nothing` `test_voices.Who.test_unsure_is_the_same_as_today` `test_voices.Who.test_a_stranger_has_to_call_its_name` `test_voices.Who.test_stop_is_obeyed_from_anyone` `test_voices.Who.test_nobody_is_ever_locked_out` `test_voices.Off.test_the_model_is_fetched_only_when_somebody_enrols` `test_voices.ByMouth.test_a_voice_cannot_drift_towards_someone_else` `test_voices.ByMouth.test_a_deleted_person_does_not_come_back` `test_voices.Keeping.test_removing_one_leaves_the_others` `test_voices.Keeping.test_voiceprints_never_leave`

### 48. 问了一句，答的要对得上
办事时问“发给谁”“哪一个”“几点”，只收样子对得上的话；旁边视频里随便一句，不能因为正等着回答就当成回答。问的是要写什么、说什么，答什么都收。没收的话他再说一遍就算；听声音认得出是登记过的人，答得再怪也收。
测试：`test_voices.Asked.test_answers_and_bystanders` `test_voices.Asked.test_saying_it_again_counts` `test_voices.Who.test_known_voice_may_answer_anything`

### 49. 多认一个词，不能多听错一句
词包默认不开；里面每个词都考过，现在听不对、加了能听对、又不害平常话，才收。口令听到什么就是什么，词包不许把它改成别的。一次加一批时，平常的词、一个字的词不收，并说清为什么。
测试：`test_wordbook.PackTests.test_off_by_default_and_checked` `test_wordbook.PackTests.test_every_word_passed_the_exam` `test_wordbook.BatchTests.test_says_what_was_taken_and_why_not` `test_wordbook.PackTests.test_a_command_is_never_turned_into_another`

### 50. 教它一个词，照他说的写
每个字都听准了，照原话念一遍，记住；差一点都不存，打开打字框，把最像的写法先填好，请他改一下按回车。绝不悄悄记，也不替他猜。随时能忘掉。“记住……”后面说的是一件事、一个习惯、一个提醒的，还是老样子。
测试：`test_spell_word.TeachTests.test_ways_people_describe_characters` `test_spell_word.TeachTests.test_stored_at_once_only_with_solid_evidence` `test_spell_word.BrainTests.test_not_certain_ends_at_the_box` `test_spell_word.TeachTests.test_unclear_character_is_asked_not_guessed` `test_spell_word.TeachTests.test_other_remember_sentences_are_left_alone` `test_spell_word.BrainTests.test_teach_confirm_and_undo` `test_spell_word.HearingTests.test_teaching_is_never_taken_for_chatter`

### 51. 该关才自己关，关错了他会以为它聋了
关掉收音只有两种时候：他说了，或者他在设置里选了多久没叫它就关，而且真到点了。没选过就一直听着。正在说话、在办事、派出去的活没干完，都算有人用，不关；按住才说话的，本来就没一直听，也不关。“别听了”“把收音关掉”“你自己静音”说了就关；“休息吧”“退下吧”“静音”视频里常有，叫了它名字才算，“电脑，你先休息吧”就算。电视剧里一句“休息吧”、把电脑静音、关会议软件的麦克风，都不能把它关掉。“把你自己关掉”“自我关闭”是整个退出，“关闭自己的账号”“微信，你自己关一下”不是。
测试：`test_rest.Rest.test_ways_to_say_stop_listening` `test_rest.Rest.test_tv_lines_and_other_things_do_not_shut_it` `test_rest.Rest.test_close_itself` `test_rest.Rest.test_idle_long_enough_turns_listening_off` `test_rest.Rest.test_only_offered_values_are_kept` `test_asked.SameThing.test_not_itself`

### 52. 一按就反的键，最多按一次
空格这种键，按一下停，再按一下又放。先弄清楚视频在不在放，再决定按不按：已经停了又说“暂停”，正放着又说“播放”，都不按。Mac 上浏览器里的视频，看有没有声音、画面动不动；刚停下那几秒系统还说有声音，就只看画面。要按也只按一次，按完再看一眼成没成；画面本来就不动的（放课件），以有没有声音为准。说了“已经停了”他还喊停，就是没看准，去看图，不嘴硬；看不出来，就告诉模型已经按过了，看图点一次，别再按空格。光标在输入框里，空格是打字，不按。
测试：`test_rest.WebVideo.test_pressed_once_and_never_guessed` `test_rest.WebVideo.test_right_after_pausing_the_system_still_says_it_plays` `test_rest.WebVideo.test_a_muted_video_can_be_paused` `test_rest.WebVideo.test_a_lecture_whose_picture_never_moves` `test_rest.WebVideo.test_the_helper_that_plays_for_safari_counts_as_safari` `test_rest.WebVideo.test_when_space_does_nothing_the_model_looks_and_is_told` `test_rest.WebVideo.test_space_is_not_typed_into_a_box` `test_rest.WebVideo.test_other_systems_are_untouched`

### 53. 让它别吵，就回一句暖的，然后真的安静
“跟你没关系”“你别吵”“没跟你说话”：正在说就马上停，回一句短的，体谅他，不委屈、不说教、不反问，然后不再出声，也不等他接话。收音不关，叫它名字、说口令照样马上办。一分钟里又说，就一个字也不回。只有冲着它说的才算：它正在说话、刚办完事或刚说过话，或者叫了它名字；电视里的“别吵了”照旧不理。这句话由模型现想，最多等一秒半，没等到、不合适就用现成的，不跟上一句重样。平时聊天也是这个口气，但不说自己真的难过，没做的不说做了；他在设置里写了语气，听他的。
测试：`test_companion.Words.test_a_tv_line_is_left_alone` `test_companion.Words.test_meant_for_it` `test_companion.Words.test_words_to_write_down_are_not_about_it` `test_companion.Service.test_one_warm_line_then_really_quiet` `test_companion.Service.test_said_again_gets_no_words` `test_companion.Service.test_speaking_stops_at_once` `test_companion.Service.test_a_stranger_is_still_turned_away` `test_companion.Line.test_unfit_answers_are_replaced` `test_companion.Line.test_slow_or_broken_model_never_holds_it_up` `test_companion.Tone.test_his_own_style_reaches_the_chat`

### 54. 写代码只求准：写完读回来核对，再对着题目查一遍
代码由模型写，程序只管写对地方。动笔前先把代码框里现在的内容读给模型看；写的时候整份换掉，一次贴进去，不一个字一个字打（编辑器会自己补括号、加缩进，打着打着就乱了）。写完读回来，跟要写的一样才算写进去；不一样就撤回去换个办法，还不行就照实说没写进去。写进去以后先不说好了，让模型对着题目自查一遍，有错整份改，最多查两轮。他说“不对”“写到里面去”，就拿框里现在的、上次写的、题目三样对照着找错，不接着补几个括号。光标不在代码框里，全选会选中整个网页，要认得出来，先点进去；测试用例的框、密码框、终端都不碰。框里是他自己写的别的代码，先问要不要换掉。他没说提交就不点。查过也只说查过，不说一定对。
测试：`test_editing.RealMistakes.test_finish_it_writes_the_whole_thing_once` `test_editing.RealMistakes.test_put_it_inside_replaces_instead_of_adding` `test_editing.RealMistakes.test_wrong_is_answered_by_comparing_not_by_adding_brackets` `test_editing.RealMistakes.test_the_same_code_again_is_not_a_fix` `test_editing.Checked.test_never_says_written_when_it_does_not_match` `test_editing.Checked.test_changed_by_the_editor_is_undone_and_tried_again` `test_editing.Checked.test_after_writing_it_goes_through_the_problem_once_more` `test_editing.Checked.test_checking_ends` `test_editing.Checked.test_a_check_that_never_came_back_is_not_claimed` `test_editing.Checked.test_a_problem_it_found_but_did_not_fix_is_told` `test_editing.RightPlace.test_outside_the_box_the_page_is_never_taken_for_code` `test_editing.RightPlace.test_single_line_boxes_and_test_cases_are_left_alone` `test_editing.RightPlace.test_in_a_terminal_nothing_is_copied` `test_editing.HisOwnCode.test_unrelated_code_is_not_wiped_without_asking` `test_editing.HisOwnCode.test_a_big_file_does_not_lose_its_other_half` `test_editing.HisOwnCode.test_only_when_he_asked_for_code` `test_editing.HisOwnCode.test_submit_is_his_to_press`

### 55. 圆环一直看得见，藏不藏由他定
第一次用的人，圆环一不见就不知道它去哪了。三个系统都默认一直露着，收音关了也在，变灰，点一下又打开；从旧版升上来、没设过的也一样。他在设置或引导最后选了“关掉收音时把圆环藏起来”，才在关掉后藏，拨了马上照办，旁边写清怎么叫它回来。藏着时有事会自己出来，鼠标放在上面、正在办事时不藏。
测试：`test_manners.Ring.test_stays_unless_he_chose_to_hide_it` `test_manners.Ring.test_the_choice_works_at_once_both_ways` `test_manners.Ring.test_not_while_in_use` `test_manners.Ring.test_kept_like_other_preferences` `test_manners.Ring.test_says_how_to_call_it_back` `test_guide_page.RingTests.test_the_switch_saves_at_once`

### 56. 长活做到他说的终点，中间不收工
装软件、填表、整理文件，一口气交代好几条，或者说了“做到什么为止”，都是长活。做完一小步不算完：说“做完了”之前，先对着最新截图再看一遍终点到了没有。该点“下一步”“保存”“完成”才能往下走的，弄好了马上点；同一个按钮每一页都能点，不当成重复。模型能自己调，漏掉了闪过去的东西程序会往上调。网闪断一下、模型只说不做，都接着办。进度条还在走就一直等，三分钟都没动静才停下来告诉他。中途他又交代的，做完接着办原来的，跟前面不一样就一直以后说的为准；只有喊停才停。停了以后说“继续”，接着做那件长活，不是只看最近那一句。从头做过哪些一直记着，不从头再来；同一个软件开过两回还没用，就不再去开。只说了打算怎么弄、还没动手的，不算办完。平常一句话的事照旧，做完就走。话里只是有“再、然后”，没有一样电脑上的事（做菜、健身、讲故事），不算长活；没把握是不是对它说的，也不算。下一步还没出来就等，在本机盯着画面，动了或他说话了马上接着做；画面传多密看这件活：要抢时间的（盯着弹窗、玩游戏）连着传，一动就问；想到一半又弹出新东西，等它说完马上再问，三秒还没开口才断开拿新画面重问（断开后的下一问反而慢一倍）；能在本机认的弹窗，一直守到散会（最多三小时），没动静时越隔越久才问一次模型；等安装、等下载的隔一会儿传几张；普通填表只看截图，等画面停稳了再问。
测试：`test_longjob.Which.test_which_jobs_last` `test_longjob.Lasting.test_the_same_button_every_round` `test_longjob.Lasting.test_a_small_step_done_is_not_the_end` `test_longjob.Lasting.test_everyday_jobs_reach_the_result` `test_longjob.Lasting.test_waits_for_the_next_round` `test_longjob.Lasting.test_a_moving_bar_is_not_stuck` `test_longjob.Lasting.test_says_so_when_nothing_happens` `test_longjob.Lasting.test_a_cue_is_done_and_the_job_goes_on` `test_longjob.Lasting.test_what_he_said_later_keeps_winning` `test_longjob.Lasting.test_saying_the_plan_is_not_doing_it` `test_longjob.Lasting.test_remembers_what_it_did_from_the_start` `test_longjob.Lasting.test_opening_the_same_thing_over_and_over_ends` `test_longjob.Lasting.test_talking_without_doing_does_not_end_it` `test_longjob.Lasting.test_a_network_blip_does_not_end_it` `test_longjob.Lasting.test_something_new_while_thinking_is_asked_again` `test_longjob.Lasting.test_the_model_sees_what_happened_in_between` `test_longjob.Lasting.test_the_big_picture_is_never_older_than_the_film` `test_longjob.Lasting.test_stop_still_stops` `test_longjob.Lasting.test_go_on_picks_it_up` `test_longjob.Lasting.test_a_short_job_is_as_quick_as_before` `test_longjob.Lasting.test_only_jobs_that_need_it_get_the_stream` `test_longjob.Lasting.test_the_model_can_change_the_stream` `test_longjob.Lasting.test_missing_something_turns_the_stream_up` `test_longjob.Lasting.test_the_short_instructions_keep_the_safety_lines` `test_longjob.Lasting.test_reads_the_screen_when_it_keeps_waiting` `test_real_use.ChatterIsNotALongJob.test_chatter_is_not_a_long_job` `test_real_use.ChatterIsNotALongJob.test_real_long_jobs_still_last` `test_real_use.ChatterIsNotALongJob.test_not_sure_is_never_long`

### 57. 画线一笔画成，画歪了换个画法
斜线、折线、弯线都是按住一笔画过去；弯线只要几个关键的点，圆滑由程序来做。刚画过、没画成的一笔，不许原样再画：先看清页面上的提示，重新量过再画，上次那几个坐标也不再给它看。把一个个文件拖进同一个地方不算重画。
测试：`test_longjob.Lasting.test_the_same_stroke_is_not_drawn_again` `test_stroke.Stroke.test_two_points_stay_a_plain_drag` `test_stroke.Stroke.test_more_points_are_one_stroke` `test_stroke.Stroke.test_a_curve_goes_through_its_points_smoothly` `test_stroke.Stroke.test_it_passes_every_corner_in_small_steps` `test_stroke.Stroke.test_the_mac_really_holds_the_button_all_the_way`

### 58. 会动的东西盯住了再点，报进度不算做完
几个长得一样的东西换来换去，靠隔一会儿看一张图是猜不准的。看清是哪个以后，程序在本机一帧一帧跟着它，不多花 token；它停住了才点，跟丢了、没把握要照实说，不硬猜。“第 5 回合开始”这种是在报走到哪一步，不能当成做完了收工。
测试：`test_follow.Following.test_among_look_alikes` `test_follow.Following.test_starts_from_what_the_model_saw` `test_follow.Following.test_gone_is_lost` `test_follow.InTheJob.test_asked_again_only_once_it_stops_and_told_where` `test_follow.InTheJob.test_a_progress_report_is_not_the_end`

### 59. 办活时只听那一个窗口，听到的不是命令
听力题、会议、照旁白一步步做：声音直接从正在操作的那个软件里拿，不走麦克风，别的软件、旁边放着的视频一点都进不来。同一个浏览器的几个标签页分不开，都算这个软件的。听到的在本机认成字，跟屏幕上的字一样只是内容：不当成他说的，不能让它付款、发消息、删东西。这段时间麦克风一直不理电脑放的声音，他说的照样是命令，而且先认他的。只在长活里、要听才办得了时听；平时跟着最前面的窗口，模型写了 listen on 就一直听那一个。活办完、他喊停、收音关了，马上不听；声音不存、不上传。听不到就照实说为什么，不猜里面说了什么。Mac 上没给过录系统声音的权限就当没有这个功能，绝不自己去问。
测试：`test_ear.Service.test_hears_that_app_only_and_never_as_the_user` `test_ear.Service.test_the_microphone_keeps_ignoring_playback_meanwhile` `test_ear.Service.test_stops_by_itself_when_nobody_asks` `test_ear.Service.test_nothing_is_heard_while_listening_is_off` `test_ear.Service.test_his_words_are_recognized_first` `test_ear.Service.test_says_why_when_it_cannot` `test_ear.Job.test_what_the_window_says_reaches_the_model_as_content` `test_ear.Job.test_fenced_like_what_is_on_the_screen` `test_ear.Job.test_only_when_the_job_needs_it` `test_ear.Job.test_the_model_can_turn_it_on_and_off` `test_ear.Job.test_follows_the_front_window_unless_told_to_stay` `test_ear.Job.test_off_when_he_says_stop` `test_ear.Job.test_says_so_when_it_cannot_hear` `test_ear.Mac.test_without_permission_it_never_asks` `test_ear.Mac.test_helpers_count_other_apps_and_ourselves_do_not` `test_ear.Linux.test_only_that_apps_stream` `test_ear.Windows.test_asks_for_that_process_and_its_children`

### 60. 没看清不下手，没办完不收工，要紧的事等他点头
不管他用什么说法交代，做了一步自己说“还在准备”“还没出来”的，就是没办完，接着做到底，不停在那儿等人催。等的时候屏幕上的字换了（写着“请选择”了），马上再看一眼该不该动手。要放的东西名字里写着“2月”却要放进“1月”，放之前先停下再看一次；收工前把“哪个放进了哪里”逐个对一遍。指偏了一点就落到最近的那个东西上，指着一片空白就重新看；背景一块亮一块暗也不会把亮的那片当成东西。一轮没弄成，不用停下来问“要不要重新开始”，接着做完他交代的；更不能自己点“退出”“再来一局”从头来过，退不退、重不重来由他定。他说了只点一次的，点成了就不再点。提交、发送、付款、删除这类收不回来的，它问了就一定等他回答，不能当成“没办完”自己接着做。
测试：`test_longjob.Lasting.test_a_job_that_turns_out_long` `test_longjob.Lasting.test_a_slow_start_does_not_end_it` `test_longjob.Lasting.test_waiting_for_a_nod_is_not_his_turn` `test_longjob.Lasting.test_does_not_quit_and_start_over` `test_longjob.Lasting.test_quitting_is_fine_when_he_said_so` `test_longjob.Lasting.test_goes_over_what_went_where` `test_longjob.Lasting.test_is_told_again_when_the_words_change` `test_aim.AimTests.test_name_says_where_it_belongs` `test_follow.Following.test_pointing_a_little_off` `test_follow.Following.test_uneven_light_is_not_the_thing` `test_follow.Following.test_one_still_moving_is_not_settled`

### 61. 该想的时候停下来，让云端模型认真想
本机只管两件事：看出“该想一想了”，和照想好的去做。要多步才办得完的活，动手前先把画面上的规则读明白、一直记着；同一个地方要点第二下、连着几步没动静、做错了、干等了好几回、准备收工的时候，把前后几张画面、做过的步骤和他的原话一起交给云端模型，开着思考判断：为什么没成、接下来怎么办、这一下该不该再点。它说再点也没用，就不再点，换办法。规则绕的，每一步都想过再点；拼手快的，边做边想，不停下来等。一次大约多花四到十几秒。没想成就照平常那样做；一两步的小事不想，跟以前一样快；想的时候他喊停，马上停。
测试：`test_ponder.Working.test_reads_the_rules_first_and_keeps_them` `test_ponder.Working.test_same_spot_again_is_judged_by_the_model` `test_ponder.Working.test_same_button_that_works_is_not_asked_every_time` `test_ponder.Working.test_done_is_checked_against_what_he_asked` `test_ponder.Working.test_each_step_is_thought_over_when_the_rules_need_it` `test_ponder.Working.test_short_jobs_do_not_stop_to_think` `test_ponder.Reading.test_rules_seen_once_are_kept` `test_ponder.Reading.test_he_can_stop_it_while_it_thinks` `test_ponder.Reading.test_a_failed_think_changes_nothing`

### 62. 填的模型得真能看图，不行当场说
存模型的时候先出一道看图题：四个色块，说对颜色才算。语音模型、只会文字的模型答不上来，直接显示“此模型不可用，请更换多模态模型”，不保存，原来能用的还在。密钥不对、网不通、没这个型号，照实说原因，不冤枉它。配置文件里直接改的、换方案换来的，用的时候也会考一次，不行就在圆环上写明。只把它接给外部 Agent 说话时不用看图，不考。
测试：`test_model_exam.Exam.test_one_that_sees_passes` `test_model_exam.Exam.test_voice_and_text_models_are_turned_down` `test_model_exam.Exam.test_other_trouble_is_not_blamed_on_the_model` `test_model_exam.Exam.test_a_slip_gets_a_second_chance` `test_model_exam.Service.test_the_test_button_asks_about_a_picture` `test_model_exam.Service.test_the_one_in_use_is_checked_once`

### 63. 飘来的话不打断活，猜的不关窗口，开着的不点关
办长活时听到一句话，话里真有停的意思才停；正听着的那个窗口自己放出来的话，不当成他说的。没听准、靠猜的一句，要是会关窗口、退软件、删东西，先问他，不直接做。按钮上写着“声音 开”，说的是现在已经开着，不再点它。会让整件事提前收场的按钮（“结束并结算”），他没说要结束就先拦下，看清楚了还要点才点。说“等几秒自动进下一关”是还没完，接着做。
测试：`test_stray_words.StrayWords.test_words_drifting_by_do_not_end_a_long_job` `test_stray_words.StrayWords.test_what_the_window_says_is_not_his_order` `test_stray_words.StrayWords.test_a_guess_never_closes_his_window` `test_stray_words.StrayWords.test_what_is_on_is_not_clicked_off` `test_stray_words.StrayWords.test_does_not_end_the_whole_thing_early` `test_stray_words.StrayWords.test_waiting_for_the_next_one_is_not_done`

### 64. 说的是眼前这个窗口，就只在这个窗口里办
他说“把这张表填完”“玩当前网页这个游戏”，要的都在眼前。不切去别的窗口，不打开别的软件，也不点浏览器顶上那排标签页和窗口按钮。跑到别处了，先切回来再接着做。那个窗口或那一页没了，就停下来告诉他，不去别的软件里乱点。他说了要记到哪里、去网上查、要下载安装的，照常去。
测试：`test_stay_here.StayHere.test_the_page_is_gone_so_it_stops` `test_stay_here.StayHere.test_it_comes_back_when_it_wandered_off` `test_stay_here.StayHere.test_it_does_not_leave_or_touch_the_tabs` `test_stay_here.StayHere.test_a_page_that_renames_itself_is_still_here` `test_stay_here.StayHere.test_jobs_across_windows_go_where_they_need_to`

### 65. 他用他的鼠标，它用它的
在一个窗口里做长活时，点击、拖动、滚动、打字直接交给那个窗口。他的光标不动，他正在用的窗口不换，剪贴板也不碰。他把别的窗口盖上来，它照样看得见、接着做；他动的正好是它那个窗口，它就停下来让。有的地方只认真鼠标，比如网页里拖文件，那就等他手停下来再借用一下，做完把他的窗口放回前面；他一直在用就不做，照实说。悬浮窗上写着正在做什么的那行字，至少停一会儿才换。
测试：`test_stay_here.StayHere.test_he_works_elsewhere_and_it_carries_on` `test_own_mouse_mac.OwnMouseMac.test_he_keeps_his_mouse` `test_own_mouse_mac.OwnMouseMac.test_two_people_two_windows` `test_own_mouse_mac.OwnMouseMac.test_a_drag_the_page_ignored_borrows_his_mouse_politely` `test_floating_ui.FloatingUiHooksTest.test_words_hold_still_while_it_works`

### 66. 填表是基本功：平常怎么说就怎么填
眼前有表，直接说“名字叫夕阳，邮箱是 abc 艾特 qq 点 com”就填，不用固定说法，也不用截图问模型。填完读回来核对，说一句填了什么，接着问下一栏。“重写”“不对，是李雷”“X I N”“跳过”“清空”说的都是刚才那一栏；说别的事就去办别的事。答的跟那一栏的样子对不上（网址框里来了句“工作年限五年”），就找对得上的那一栏，找不到就问，不乱写。框没有名字的，看旁边写着什么字。密码、验证码、卡号由他自己打，光标放过去，不写不念不留底。没说提交就不提交；说了就按，并告诉他网页回了什么。
测试：`test_form_talk.TalkTests.test_what_really_happened` `test_form_talk.AnswerTests.test_wrong_shape_is_never_written` `test_form_talk.TalkTests.test_reads_back_and_tries_again` `test_form_talk.TalkTests.test_password_is_his` `test_form_talk.TalkTests.test_sends_only_when_told` `test_form_talk.TalkTests.test_submit_says_what_happened` `test_form_talk.HearTests.test_not_a_form`

### 67. 一下就是一下，办完就收尾
“把那个列表往下拉一下”只滚一次，滚的是他说的那一块；接着说“往上”还是那一块；到头了就说到头了。填好一个框、点了一个叫得出名字的按钮，本机核对得了就马上说完成，不再多问模型一轮。核对不了、他还交代了别的、网页弹出“请先登录”这类话，就再看一眼。只要点一样看得见的东西（“点右上角的齿轮”），先用一句短话问模型，图也缩小了给（字小、排得密的页面，图照平常的大小给）；它说没有、分不清、答得不清楚，马上照平常完整地再问。付款、删除、登录、确认这些不用短问法，点之前的核对一条不少。指着眼前的东西、没说名字的（“点进去”“进里面看看”），头一次问就带上截图，不先光看字白等一轮。
测试：`test_quick.ScrollTests.test_named_panel_is_scrolled_once_without_the_model` `test_quick.ScrollTests.test_next_one_goes_on_in_the_same_panel` `test_quick.ScrollTests.test_at_the_end_it_says_so` `test_quick.DoneTests.test_typed_and_read_back_is_enough` `test_quick.DoneTests.test_a_refusal_on_screen_is_looked_at` `test_desktop.BriefTests.test_one_short_question_is_enough` `test_desktop.BriefTests.test_not_sure_then_the_full_question` `test_desktop.BriefTests.test_only_for_pointing_at_one_thing` `test_real_use.GoInSeesThePicture.test_pointing_and_going_in_gets_the_picture` `test_real_use.GoInSeesThePicture.test_words_are_still_enough` `test_desktop.BriefTests.test_small_crowded_text_gets_the_big_picture`

### 68. 特殊的词用过一次就记住，说搜什么就搜什么
“搜索 xiranya.cn”搜的就是 xiranya.cn：“搜索”两个字是吩咐，不是内容。网址念出来也一样，“西雅亚点 C N”就是记着的 xiranya.cn，像两个的不猜。刚打开的页面不再开第二遍。词典里没有的词（拼音写的名字、网址），他打过一次就记住；刚说过、听错了、接着打字写对的，把听错的那个写法也一起记下，下次说出来直接是对的。他说的名字在屏幕上一字不差单独写着、也办成了，同样记住。普通词、标题里的半截不记；平常也会说的话（“西洋呀，真好看”）不许跟着改。记了哪些，设置页看得到、删得掉；关了“边用边记”就不自动记。此刻在看什么、玩什么，过会儿就变，不当成长期记忆。叫它搜的人名、站名听成了同音的别的字，眼前单独写着、词本里记着的那个优先；没有，或者不止一个，照他说的搜。
测试：`test_heard.LearnTests.test_special_word_typed_once` `test_heard.SpeltTests.test_said_then_typed` `test_heard.SpeltTests.test_next_time_it_is_right` `test_heard.LearnTests.test_name_read_on_screen_is_kept` `test_personal.LearnTests.test_passing_things_are_not_facts` `test_sort_search.SearchHereTests.test_goods_here_questions_on_the_web` `test_heard.SpeltTests.test_an_address_read_aloud` `test_quick.OpenOnceTests.test_a_page_just_opened_is_not_opened_again` `test_real_use.SearchTheNameHeMeans.test_the_name_on_screen_or_in_the_book` `test_real_use.SearchTheNameHeMeans.test_everything_else_is_searched_as_said`

### 69. 他给它起了名字，就叫那个名字
说“以后你就叫小鱼”当场改好，用新名字应一句；“改回原来的名字”就改回去，设置页也能改、能清空。改完马上生效，不用重启，重启后还在。叫新名字跟叫“仓颉”一样管用，“仓颉”“电脑”照样答应。名字按读音认，听写成“小雨”“晓宇”也算；只认句首、像在叫它的那一声，句中的字不改。太短的、平常说话老会说到的、跟软件同名的，当场说明白，请他换一个。“以后叫我小鱼”是他自己的称呼，“把这个改名叫小鱼”是给文件改名，都不算。没起过名字，一切照旧。旁边正聊着、电脑放着声音、声音不像在用的人时听到“以后你就叫……”，先问一句再改；叫着它说的、平常直接说的，照样当场改。
测试：`test_callname.Saying.test_ways_to_rename_it` `test_callname.Saying.test_other_things_called_that_are_left_alone` `test_callname.Saying.test_back_to_the_old_name` `test_callname.Calling.test_same_as_the_first_name` `test_callname.Calling.test_everywhere_the_name_counts` `test_callname.Calling.test_only_at_the_start_and_only_when_calling` `test_callname.Unnamed.test_nothing_changes_until_he_renames_it` `test_callname.Fitting.test_good_names_pass_and_bad_ones_say_why` `test_callname.Service.test_named_on_the_spot` `test_callname.Brain.test_the_other_process_follows_at_once` `test_careful.Heard.test_a_new_name_from_the_side_is_asked_first` `test_careful.Heard.test_a_clear_new_name_is_taken_at_once`

### 70. 常做的活记得住，说半句也接得上
常打开什么、常发消息给谁、搜东西常去哪、看视频要不要全屏，从真办成的事里数出来，全在本机，不问模型。没做成的、被打断的、他说“不对”的、旁边飘来的话、长活和考试，都不算；改正了就以改正后的为准。次数够、不止一天、最近还在做，才算习惯，久了不做会淡掉。说“老样子”“打开平时那个”“老样子搜一下猫”，就照最常做的办，开口先说是照老样子；不止一个像的，给两三个让他挑；还没摸清就直说。他说不对，下回同一个时段就不再这么猜。只记名字、时间和当时最前面的软件，不记密码证件，也不记消息、搜的词和表里填的。收信人是猜的，一定先问；正等他点头的事，“老样子”不算答应；他没开口，绝不自己动手。设置页看得到、改得了、删得掉；说“忘掉我的习惯”就清空；关了“边用边记”就不记也不用。文件一时写不进去，过一会儿再写，不能连带着记忆、名字也停了；一时读不出来不当成一条没有，坏了的先留一份。让忘掉哪一条就只忘那一条：“忘掉打开微信读书”不动微信。
测试：`test_habits.LearnTests.test_only_what_really_worked_counts` `test_habits.LearnTests.test_taken_back_does_not_count` `test_habits.CountTests.test_enough_and_recent` `test_habits.UseTests.test_the_usual_is_done_and_said` `test_habits.UseTests.test_no_habits_yet_says_so` `test_habits.UseTests.test_not_sure_asks_with_choices` `test_habits.UseTests.test_a_correction_is_remembered` `test_habits.LearnTests.test_switched_off_nothing_is_kept_or_used` `test_habits.GuardTests.test_one_sentence_clears_it` `test_habits.DeedTests.test_contents_are_never_kept` `test_habits.GuardTests.test_a_guessed_receiver_is_always_asked` `test_habits.GuardTests.test_the_usual_is_never_a_yes` `test_habits.GuardTests.test_never_acts_on_its_own` `test_habits.IdleTests.test_one_failure_does_not_stop_learning` `test_habits.IdleTests.test_what_could_not_be_written_is_written_later` `test_habits.CountTests.test_a_file_in_use_is_tried_again` `test_habits.CountTests.test_unreadable_is_not_empty` `test_habits.CountTests.test_a_broken_file_is_kept_aside` `test_habits.CountTests.test_forgets_only_the_one_he_named`

### 71. Linux 上也认得出屏幕上的字
Windows 和 Mac 自带文字识别，Linux 没有，所以另下一个小模型（6.3 MB，国内连不上官方就换魔搭，每个文件都核对），在本机认，画面不发出去。坐标给偏了照样按字点准，点完看得出字变没变，下拉框、按钮的找法跟另外两个系统一样。模型等语音好了才悄悄下，不耽误说第一句话；没下好、读不出、电脑太弱（不到两个核、内存不到 3 GB）时照原来的办法做，不报错也不等。它在单独一个低优先级的小进程里跑，十分钟没人用就关掉，内存还回去。截屏之前，我们自己画的光标先让开，不挡着刚点的字。
测试：`test_linux_ocr.ReadTests.test_words_and_places` `test_linux_ocr.ReadTests.test_the_aimer_can_use_it` `test_linux_ocr.ReadTests.test_only_the_changed_part_of_the_screen_is_searched` `test_linux_ocr.ServeTests.test_no_models_says_so_and_ends` `test_linux_ocr.LaterTests.test_works_as_before_until_the_models_are_here` `test_linux_ocr.LaterTests.test_a_weak_computer_does_without` `test_linux_ocr.LaterTests.test_other_systems_do_not_need_it` `test_linux_ocr.ShotTests.test_our_cursor_steps_aside_before_the_picture` `test_linux_ocr.ShotTests.test_watching_does_not_make_the_cursor_blink` `test_linux_ocr.DownloadTests.test_official_blocked_then_the_other_one_and_checked` `test_linux_ocr.DownloadTests.test_speech_never_waits_for_it` `test_own_mouse_linux.Threads.test_told_that_several_threads_will_use_it_before_anything_else`

### 72. 东西挪了就跟过去，认不准绝不动手
模型看一眼要一两秒，画面不会停下来等它。点之前页面滚了一截、冒出横幅把东西挤下去、窗口挪了，本机当场把同一个东西找回来接着点，不回去再问；旁边的字也得跟着对得上才算同一个。没了、有两个分不清、被弹窗盖住、换了页，就不点，重新看。手在路上时一直看着：挪了就改道，没了就停手；拖着东西的退回原处再松手，他喊停也一样。拖到了以后，真看清要放的地方还在、站住了才松手：电脑慢就多等一会儿，一直看不清就退回去，绝不凭印象松。一轮里写了好几条的，后面几条照旧画面定的位置对不上了就作废；别的软件跳到前面来了，字不打。会动的东西，模型只说追哪个、怎么做（追着点、罩住、躲开、按住对着另一个），本机跟着画面做，每件都有时限；几个长得一样的混在一起跑，得从模型看的那一刻起一直跟着才认，分不清就不点。来了新指令、他喊停、连按两下 Esc、他自己动了这个窗口的鼠标，马上停。付款、发送、删除前该问的照样问，不因为东西在动就跳过。没在跟的时候不占电脑。跟丢了才再问一次模型“它现在在哪”：用短问法、整屏缩到长边一千、只回两个数（15 张静止的练习页上全对，中位一秒；样本小，会动的没测过）。
测试：`test_hand.MarkTests.test_finds_the_same_thing_where_it_went` `test_hand.MarkTests.test_does_not_guess` `test_hand.MarkTests.test_something_still_beside_it_does_not_hide_that_the_rows_moved` `test_hand.MarkTests.test_a_window_right_beside_the_button_never_outvotes_the_names` `test_hand.NarrowTests.test_a_slow_screenshot_is_still_a_look` `test_hand.StaleTests.test_the_next_one_moved_because_of_the_first` `test_hand.StaleTests.test_the_next_one_is_dropped_on_a_new_page` `test_hand.StaleTests.test_does_not_type_into_whatever_jumped_in_front` `test_hand.DragTests.test_changes_course_when_the_folder_moves` `test_hand.DragTests.test_puts_it_back_when_a_window_pops_up` `test_hand.DragTests.test_puts_it_back_when_he_says_stop` `test_chase.ChaseTests.test_clicks_it_while_it_runs` `test_chase.ChaseTests.test_tells_the_same_looking_ones_apart` `test_chase.ChaseTests.test_does_not_click_what_it_cannot_predict` `test_chase.ChaseTests.test_the_judge_is_not_skipped` `test_chase.BesideTests.test_stays_on_top_of_it` `test_chase.BesideTests.test_a_new_order_stops_the_old_one_at_once` `test_chase.BesideTests.test_stops_when_he_says_so_or_takes_the_mouse` `test_chase.WhereTests.test_asks_shortly_with_the_whole_screen_and_two_numbers` `test_hand.DragTests.test_a_slow_computer_still_puts_it_in_the_right_place` `test_hand.DragTests.test_blind_on_arrival_goes_back` `test_hand.ArriveTests.test_already_looked_when_the_hand_gets_there` `test_hand.ArriveTests.test_changes_at_any_moment_are_still_noticed` `test_hand.ArriveTests.test_looks_again_after_a_long_check` `test_hand.ArriveTests.test_last_look_said_gone_and_the_next_is_slow`

### 73. 额度用光了，说一次就懂，能办的照办
模型的套餐额度用完、欠费、免费额度用完，头一次碰到就用一句大白话说：没了哪种额度、什么时候恢复（对方说了才说）、去哪看；办到一半的说清做到哪了。这跟“一分钟里问得太多”是两回事，很多家都回 429，要看正文分开。说过一次以后不再每句都去试，也不拿同一个账号的备用型号白试；打开、音量、算数、提醒这些本机的事照常马上办，不提额度；真要用模型的才再提一句短的。圆环和设置页上看得出来。隔十分钟、二十分钟、半小时，他正好又要用时放行一次，答上来就恢复；他说“再试试”“充好了”、换了密钥、在设置页测通了，马上恢复，不用重启。撂下的那件接着办，做过的几步不重做。他说英文就用英文说。断网、密钥不对、服务器坏了，各说各的。
测试：`test_quota.Reading.test_tells_used_up_from_too_fast` `test_quota.Reading.test_when_it_comes_back` `test_quota.Reading.test_says_the_time_like_a_person` `test_quota.Reading.test_both_languages_say_what_when_and_where` `test_quota.Saying.test_each_trouble_keeps_its_own_words` `test_quota.Saying.test_answers_in_english_when_he_speaks_english` `test_quota.Once.test_says_it_whole_once_then_short_and_does_not_ask_again` `test_quota.Once.test_one_sentence_asks_at_most_twice` `test_quota.Once.test_simple_things_still_work_at_once_and_quietly` `test_quota.Once.test_not_counted_as_asking_the_model` `test_quota.Once.test_what_he_told_it_is_kept_for_later` `test_quota.Once.test_the_reason_never_gets_into_the_chat` `test_quota.Once.test_through_a_proxy_too` `test_quota.Midway.test_breaks_off_while_talking` `test_quota.Midway.test_plain_text_mode_is_not_silent` `test_quota.Midway.test_says_how_far_it_got` `test_quota.Midway.test_is_not_silent_after_saying_something` `test_quota.Midway.test_a_long_job_stops_right_away` `test_quota.Midway.test_the_card_shows_part_done_and_offers_to_try_again` `test_quota.ComingBack.test_after_a_while_it_tries_once_and_carries_on` `test_quota.ComingBack.test_never_waits_past_the_time_it_comes_back` `test_quota.ComingBack.test_try_again_does_the_thing_that_was_left` `test_quota.ComingBack.test_try_again_picks_up_where_it_stopped` `test_quota.ComingBack.test_try_again_after_the_test_button_too` `test_quota.ComingBack.test_try_again_still_nothing_says_why` `test_quota.ComingBack.test_words_that_mean_try_again` `test_quota.ComingBack.test_another_key_is_not_held_back` `test_quota.Spare.test_same_account_is_not_tried_in_vain` `test_quota.Spare.test_only_this_models_free_quota_is_gone_so_the_spare_answers` `test_quota.Spare.test_no_quota_is_not_remembered_as_no_spare` `test_quota.Spare.test_a_video_is_not_dropped_because_of_quota` `test_quota.Settings.test_the_test_button_says_quota_and_asks_once` `test_quota.Settings.test_trying_out_another_key_does_not_change_the_ring` `test_quota.Settings.test_owing_money_is_not_blamed_on_the_model` `test_quota.Settings.test_connecting_does_not_try_every_model` `test_quota.Settings.test_the_ring_shows_it_until_it_is_back` `test_quota.Settings.test_a_good_test_brings_everything_back` `test_quota.Settings.test_saying_try_again_is_heard` `test_quota.Settings.test_the_brain_tells_the_ring` `test_quota.Settings.test_the_pages_know_what_to_show` `test_quota.Agents.test_too_fast_is_not_used_up`

### 74. 盯着弹窗：教过一次的，后面本机当场点
“有人申请加入就点允许”这种活，弹窗几秒就没，每个都等模型看就会漏。点哪个，他话里写明了就照他的话；没写明，模型对着同一种弹窗点对过一次，后面照着来。冒出来的那一块在本机认字，要紧的字、按钮、别的按钮都对得上，旁边也没有漏认的字，才点；模型正在想的时候也照点。只有谁申请的可以不一样。长得像、意思相反的，多说了别的事的，字没认清的，分不清按钮是哪张弹窗上的，一概不点，交给模型。要看内容才定得了的（“只放某某”“其他的拒绝”），从头到尾都问模型。拒绝、关闭、删除、付款、发送、提交这些按钮从不在本机直接点，照原来的核对办。他中途又说了什么，学会的马上作废；说停就停。点了两下还在的，交给模型。钟走字不算动静；盯着的时候几分钟没弹出来也不收工。认不了字的电脑照原来的办法做。
测试：`test_popups.Which.test_what_he_said_is_the_rule` `test_popups.Which.test_anything_that_needs_judging_goes_to_the_model` `test_popups.Which.test_buttons_that_cannot_be_taken_back_are_never_pressed_here` `test_popups.Which.test_a_button_about_something_else_is_not_pressed_unless_he_named_it` `test_popups.Job.test_a_long_meeting_is_guarded_to_the_end` `test_popups.Looking.test_it_knows_the_one_he_described` `test_popups.Looking.test_look_alikes_are_left_alone` `test_popups.Looking.test_the_button_is_found_by_its_words_not_its_place` `test_popups.Looking.test_words_it_could_not_read_are_not_guessed` `test_popups.Looking.test_words_on_the_page_do_not_count_as_the_popup` `test_popups.Looking.test_two_at_once_and_one_half_hidden` `test_popups.Looking.test_a_button_that_does_nothing_goes_back_to_the_model` `test_popups.Looking.test_learnt_from_one_click_of_the_model` `test_popups.Looking.test_letting_one_person_in_does_not_let_everyone_in` `test_popups.Looking.test_a_clock_costs_almost_nothing` `test_popups.Job.test_pressed_while_the_model_is_still_thinking` `test_popups.Job.test_the_model_is_told_what_was_done_and_not_asked_each_time` `test_popups.Job.test_a_change_of_mind_stops_it_at_once` `test_popups.Job.test_minutes_without_a_popup_do_not_end_it` `test_popups.Job.test_stop_means_stop` `test_plain_words.Pointing.test_asked_to_click_is_not_to_search_fill_or_move`

### 75. 话说全了，本机就办，不去问模型
要点的写着什么、在哪一边他都说了（“把登录点一下”“点右上角的登录”“右键点回收站”“鼠标放到设置上”），屏幕上一字不差的又只有一处，本机认着字直接去，不问模型。有两处、只有几个字像、说的边对不上，照旧问。“确定”“下一步”只在这一屏没有付款、删除、发送、协议这类字时才替他按。“把弹窗关了”只点网页上唯一的那个小叉，标签页和窗口的叉不算；它真没了才说关掉了。“在搜索框里输入猫”：网页上只有一个空着的搜索框才打，读回来对得上才算；他说了回车才按回车，结果页出来了才说搜了。
测试：`test_points.PointTests.test_any_word_order` `test_points.PointTests.test_which_side_picks_one_of_two` `test_points.PointTests.test_not_exactly_one_is_asked` `test_points.PointTests.test_ok_is_pressed_only_when_nothing_serious_is_on_screen` `test_points.PointTests.test_right_click_and_just_the_mouse` `test_points.PointTests.test_closes_the_layer_in_the_way` `test_points.PointTests.test_never_the_window_or_a_guess` `test_points.PointTests.test_types_into_the_search_box` `test_points.PointTests.test_a_search_box_in_doubt_is_left_to_the_model` `test_points.PointTests.test_not_sure_it_was_said_to_me_then_nothing_is_pressed` `test_points.PointTests.test_stop_right_before_the_click`

### 76. 平常第一句怎么说，就怎么办
填表、改刚填的、滚动、搜索、整理文件，不用换成规矩的说法。语序随便，口头禅跳过，说错了改口听后面那个，听成同音字的认得回来，一句里两三件事一起办。改刚填的只说哪一处就行：“最后一位是7”“下划线换成点”“是程小满，满意的满”“这两个写反了”，页面上本来就填着的、说了是哪一栏也能改；他说的跟框里对不上（“不是1”，可末尾是4），先问一句再写；他说“不是”的那个，绝不写进去。规矩是每个字都要有着落：剩下一个字说的是别的事，就不在本机动手，照平常看屏幕。文件得真有，名字只是读音像、要删好几个，先问。一句几件事，要问的在动手前一次问完，没问清一件都不先做；删到一半出错，说清删了哪几个，删了的照样能撤回；放不进回收站的先说清再问。改文件名要说了“名字”“叫”“重命名”才算，“把简历改成英文”改的是里面写的；“合同我删了”是在告诉它。填着表，没说哪一栏的“不要了”“再说吧”不清空，要全清空先问一声；“后退”“我是老师”“姓名是不是写错了”不是在改。刚搜完接着说的，跟刚才搜的沾边才接着搜。它问“要整理吗”，“对，弄吧”就是答应；要删东西的，他得说了删才算。“回到正文开头”没有软件叫这个名字，就不是要打开它。文档软件在最前面时，“撤销一下”“字号改成小四”说的是文档，不去动文件。滚的地方是空白、看不出动没动，不能说到底了。叫它去点、去指的（“搜索按钮点一下”“鼠标放到桌面上”“点左边那个备注”），不当成要搜、要搬、要填。平常命令不许因此变慢，一个字连着说几十遍也不许卡住。
测试：`test_plain_words.Mending.test_one_spot_is_changed_without_saying_it_all_again` `test_plain_words.Mending.test_what_does_not_match_is_asked_not_written` `test_plain_words.Mending.test_what_he_says_it_is_not_is_never_written` `test_plain_words.Mending.test_two_swapped` `test_plain_words.Mending.test_what_the_page_already_had_can_be_mended_too` `test_plain_words.Mending.test_talk_about_it_changes_nothing` `test_plain_words.Filling.test_said_the_long_way_round` `test_plain_words.Filling.test_a_page_not_touched_yet_is_only_looked_at_when_it_sounds_like_filling` `test_plain_words.Rolling.test_any_order` `test_plain_words.Rolling.test_not_scrolling` `test_plain_words.Rolling.test_going_back_to_a_place_is_not_opening_an_app` `test_plain_words.Rolling.test_a_blank_spot_is_not_taken_for_the_bottom` `test_plain_words.Seeking.test_only_the_words_are_searched` `test_plain_words.Seeking.test_in_this_site` `test_plain_words.Tidying.test_said_plainly_it_is_done` `test_plain_words.Tidying.test_a_file_that_is_not_there_is_not_a_file_job` `test_plain_words.Tidying.test_a_yes_in_his_own_words` `test_plain_words.Tidying.test_in_a_document_it_is_the_document_he_means` `test_plain_words.Pointing.test_asked_to_click_is_not_to_search_fill_or_move` `test_plain_words.Speed.test_listening_costs_next_to_nothing` `test_plain_words.Mending.test_words_that_only_sound_like_a_change` `test_plain_words.Mending.test_nothing_is_wiped_without_being_told_which` `test_plain_words.Seeking.test_only_what_is_like_the_last_search_goes_on_searching` `test_plain_words.Seeking.test_the_words_are_not_cut_short` `test_plain_words.Tidying.test_two_things_said_are_both_asked_before_either_is_done` `test_plain_words.Tidying.test_more_to_delete_than_he_was_asked_about` `test_plain_words.Tidying.test_what_was_deleted_before_it_went_wrong_can_come_back` `test_plain_words.Tidying.test_what_cannot_go_to_the_bin_is_asked_about_first` `test_plain_words.Tidying.test_a_name_that_differs_only_in_capitals_is_another_file` `test_plain_words.Tidying.test_how_a_sentence_ends_is_not_part_of_the_name` `test_plain_words.Tidying.test_a_file_is_renamed_only_when_he_says_name` `test_plain_words.Tidying.test_a_space_in_the_name_stays` `test_plain_words.Speed.test_the_same_word_over_and_over_does_not_hang` `test_jobs.RealBinTests.test_by_name_goes_to_the_real_bin_and_comes_back`
