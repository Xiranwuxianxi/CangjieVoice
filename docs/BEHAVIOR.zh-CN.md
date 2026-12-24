# 操作规范

[English](BEHAVIOR.md)

它替人操作电脑时必须守的规矩。改代码之前先读一遍；**每条都写着守着它的测试**，违反了测试就通不过。
真机上又出了新问题，先在这里加一条、配上测试，再改代码。`tests/test_behavior.py` 会检查：每条都有测试，写的测试真的存在，中英文两份一致。

## 听

### 1. 说一遍就办
一句话只许说一次。上一件事被叫停，不能连累这一句；认得的软件又说了一遍，就马上再做一次，不去琢磨半天。
测试：`test_notes.StopFlag.test_a_stop_is_for_the_last_job_only` `test_behavior.InFront.test_same_open_again_is_done_again_not_pondered`

### 2. 自己说的话不算用户说的
喇叭里放出来的声音会被话筒收回来：整句是自己说的就扔掉；前半句是自己的、后半句是用户的，只留后半句。
测试：`test_behavior.OwnVoice.test_its_own_words_are_cut_off` `test_behavior.OwnVoice.test_his_words_stay`

### 3. 不是对它说的，就不出声
旁边人聊天、视频里的声音、半句没头没尾的话，不回应，也不反问“没听清”。
测试：`test_converse.TalkTests.test_background_speech_stays_silent` `test_heard.LearnTests.test_noise_never_opens_the_box`

### 4. 接着上一步想
打开或新建了记事本，接着说的就是要记的内容；“放到前面来”说的就是刚打开的那个。不用他每次交代要干什么。
测试：`test_notes.Turns.test_open_then_talk` `test_behavior.InFront.test_bring_it_forward_means_what_was_just_opened`

## 做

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
目标窗口还没到最前面，不打字；画面变了，不照着旧位置点；同一个没反应的地方，不点第二次。
测试：`test_finder.Honest.test_does_not_type_blind_after_opening` `test_desktop.TestRunner.test_same_dead_spot_is_clicked_only_once`

### 9. 消息只发一次，只发给对的人
收信人对不上就不打字；已经发出去的，不再发第二遍。
测试：`test_chat.SendTests.test_right_person_once` `test_chat.SendTests.test_wrong_chat_types_nothing` `test_app_steps.SendOnceTests.test_never_sent_twice`

### 10. 不毁用户的东西
不往他原有的文件里乱写，不全选覆盖，没让存就不存；没发出去的草稿不动。
测试：`test_finder.KeepUserFiles.test_never_wipes_or_overwrites` `test_chat.SendTests.test_draft_is_left_alone`

### 11. 收不回来的，先问一句
关机、清空回收站、强制结束、断网，问过才做。不吭声不算答应。
测试：`test_everyday.BrainTests.test_pc_jobs_ask_before_what_cannot_be_undone` `test_live.AskTests.test_silence_is_not_a_yes`

### 12. 密码、付款、验证码，人来
看到就停下，说清楚轮到他了。
测试：`test_desktop.TestProtocol.test_element_table_masks_sensitive` `test_phase_b.TestClickElement.test_retry_by_id_and_sensitive_id_refused` `test_live.AllNextTests.test_stops_where_he_has_to_decide`

### 13. 他在用鼠标，就让他先用
他动鼠标、敲键盘时先等着，不跟他抢。
测试：`test_live.YieldTests.test_waits_while_he_uses_the_mouse`

### 14. 说停就停
不管正在说话还是正在动手，听到“停”马上停。
测试：`test_finder.FakeConfigBrain.test_halt_stops_the_run` `test_barge_in.HeardTests.test_understood_words_stop_it`

### 15. 快捷键只按该按的
每个键、每次点击都写明带着哪些修饰键，上一次按的不许带到下一次。
测试：`test_notes.Keys.test_every_event_says_which_modifiers_are_held`

## 说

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
正说着话被插话，先停下来听。
测试：`test_barge_in.HushTests.test_quiet_at_once_then_stops_for_real` `test_barge_in.YieldTests.test_waits_until_you_finish`
