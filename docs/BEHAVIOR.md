# Behaviour rules

[中文](BEHAVIOR.zh-CN.md)

Rules it must keep when operating someone's computer. Read them before changing code. **Each rule names the tests that guard it**; break the rule and the tests fail.
When something new goes wrong on a real machine, add a rule here with a test first, then change the code. `tests/test_behavior.py` checks that every rule has tests, that those tests exist, and that both languages match.

## Listening

### 1. Say it once
A request should only need saying once. Stopping the previous job must not stop this one. If a known app is asked for again, do it again right away instead of pondering.
Tests: `test_notes.StopFlag.test_a_stop_is_for_the_last_job_only` `test_behavior.InFront.test_same_open_again_is_done_again_not_pondered`

### 2. Its own voice is not the user
The microphone picks up the speaker. Drop a sentence that is entirely its own; if the first half is its own and the rest is the user's, keep the rest.
Tests: `test_behavior.OwnVoice.test_its_own_words_are_cut_off` `test_behavior.OwnVoice.test_his_words_stay`

### 3. Not for it? Stay silent
Other people talking, sound from a video, half a sentence out of nowhere: no answer, and no "I didn't catch that". One wrong sentence let in must not let in the next through its own question: after small talk, only what really answers that question counts. A doubtful sentence naming something nobody knows moves nothing on screen.
Tests: `test_converse.TalkTests.test_background_speech_stays_silent` `test_heard.LearnTests.test_noise_never_opens_the_box` `test_background.Door.test_the_five_that_got_in` `test_background.Door.test_background_stays_out` `test_background.Door.test_real_words_still_get_in` `test_background.Quiet.test_a_doubtful_remark_gets_no_reply` `test_background.Quiet.test_a_name_nobody_knows_moves_nothing`

### 4. Think from the last step
After a note is opened or created, what is said next is the note. "Bring it to the front" means what was just opened. The user should not have to explain each time.
Tests: `test_notes.Turns.test_open_then_talk` `test_behavior.InFront.test_bring_it_forward_means_what_was_just_opened`

## Acting

### 5. Opened means the user can see it
A window counts as open only when it is in front and visible. If it is not in front, say so; never say "opened".
Tests: `test_behavior.InFront.test_open_means_he_can_see_it` `test_behavior.InFront.test_mac_raises_the_window_itself`

### 6. Do what was asked, not one step more
"Look at / open / switch to" means open it and show it. No typing, and certainly no Enter to send. Stop once it is done.
Tests: `test_behavior.OnlyLook.test_looking_never_types_or_sends` `test_page.RunTests.test_opening_what_he_said_ends_there`

### 7. Typed text is exact
Not altered by an input method, no stray reference numbers, not typed twice. Missing letters are filled in, or reported.
Tests: `test_behavior.OnlyLook.test_a_quoted_number_is_a_place_not_text` `test_finder.TypedTextArrives.test_pushed_until_complete` `test_finder.TypedTextArrives.test_missing_letters_are_reported`

### 8. Not sure of the target? Hands off
Do not type until the target window is in front, do not click old positions on a changed screen, do not click the same dead spot twice.
Tests: `test_finder.Honest.test_does_not_type_blind_after_opening` `test_desktop.TestRunner.test_same_dead_spot_is_clicked_only_once`

### 9. Messages go once, to the right person
If the recipient does not match, type nothing. What was sent is never sent again.
Tests: `test_chat.SendTests.test_right_person_once` `test_chat.SendTests.test_wrong_chat_types_nothing` `test_app_steps.SendOnceTests.test_never_sent_twice`

### 10. Never damage the user's work
Do not write into existing files, do not select all and overwrite, do not save unasked, leave unsent drafts alone. If the user did not ask to close or delete, a shortcut (Cmd+W, Cmd+Q, Alt+F4, the delete key) counts the same as clicking the cross: not allowed. What it opened itself for this task may be closed.
Tests: `test_finder.KeepUserFiles.test_never_wipes_or_overwrites` `test_chat.SendTests.test_draft_is_left_alone` `test_background.Shut.test_keys_count_as_closing` `test_background.Shut.test_what_it_opened_itself_may_be_closed` `test_background.Shut.test_when_he_asked_it_still_works`

### 11. Ask before what cannot be undone
Shut down, empty the trash, force quit, go offline: ask first. Silence is not a yes.
Tests: `test_everyday.BrainTests.test_pc_jobs_ask_before_what_cannot_be_undone` `test_live.AskTests.test_silence_is_not_a_yes`

### 12. Passwords, payments and codes are for people
Stop there and say it is the user's turn.
Tests: `test_desktop.TestProtocol.test_element_table_masks_sensitive` `test_phase_b.TestClickElement.test_retry_by_id_and_sensitive_id_refused` `test_live.AllNextTests.test_stops_where_he_has_to_decide`

### 13. The user's mouse comes first
Wait while the user is using the mouse or keyboard.
Tests: `test_live.YieldTests.test_waits_while_he_uses_the_mouse`

### 14. Stop means stop
Whether it is talking or acting, "stop" takes effect at once.
Tests: `test_finder.FakeConfigBrain.test_halt_stops_the_run` `test_barge_in.HeardTests.test_understood_words_stop_it`

### 15. Press only the keys that were meant
Every key and click states its modifiers. Nothing carries over from the previous one.
Tests: `test_notes.Keys.test_every_event_says_which_modifiers_are_held`

## Speaking

### 16. Say it is done only when it is done
If it failed, say so and where it got stuck. If nothing was done, never say "done".
Tests: `test_finder.Honest.test_nothing_done_cannot_claim_success` `test_office.RunnerOfficeTests.test_not_verified_is_not_claimed` `test_chat.SendTests.test_not_sent_is_not_called_sent`

### 17. Asked what it did, tell the truth
"What are you doing?", "Why did you type twice?": list the steps really taken, and own up to extra ones. Do not make things up or ignore the question.
Tests: `test_behavior.Honest.test_says_what_it_really_did` `test_behavior.Honest.test_other_questions_are_not_about_it`

### 18. Unsure of a name? Ask one specific question
If two names fit, offer both. Remember the answer and do not ask again.
Tests: `test_finder.Searching.test_two_same_names_are_asked_and_answered` `test_heard.LearnTests.test_known_name_is_not_asked_again`

### 19. When the user speaks, it stops talking
If interrupted while speaking, stop and listen first. Something said while it is working does not always mean stop; find out which kind it is. “停” (stop) or “不对” (wrong): stop at once, say a word, then look for the mistake. A detail for the job in hand: add it and carry on. A different job: say it is next, finish the current one, then do them one by one. If it cannot tell locally, it asks the model; if the model does not answer, the new sentence waits its turn. The job in hand is never thrown away and nothing the user said is lost.
Tests: `test_barge_in.HushTests.test_quiet_at_once_then_stops_for_real` `test_barge_in.YieldTests.test_waits_until_you_finish` `test_interject.Midway.test_plain_stop_words_need_no_model` `test_interject.Midway.test_a_stray_no_does_not_stop_it` `test_interject.Midway.test_a_correction_stops_it_and_it_looks_for_the_mistake` `test_interject.Midway.test_a_detail_goes_into_the_job_in_hand` `test_interject.Midway.test_another_job_waits_its_turn_and_is_acknowledged` `test_interject.Midway.test_no_answer_means_wait_never_stop_never_lose` `test_interject.Apart.test_several_things_said_in_a_row_are_done_one_by_one`

## Working together

### 20. What it heard and what it will do are shown apart
The window shows “heard …” (his words) and “about to …” (the next action) separately, before acting. When it can hear but not act (permission missing, no model, no agent attached) it says what is missing instead of just “listening”.
Tests: `test_manners.Before.test_announced_before_it_happens` `test_manners.Hearing.test_says_when_it_hears_but_cannot_act`

### 21. Give a word before touching what he is working on
Before switching windows, changing the content in front of him or closing something, the window says so. A hint, not a dialog.
Tests: `test_manners.Before.test_says_when_it_touches_what_he_is_doing`

### 22. A correction changes only the wrong part
“Not Wang Wei, Wang Wēi”: swap the recipient, keep everything else, never ask for the whole sentence again. If it was already sent, say so and ask before sending another. If the two sound identical, ask him to type it. Changing a time replaces the reminder just set.
Tests: `test_manners.Fixing.test_only_the_wrong_part_changes` `test_manners.Fixing.test_the_rest_of_the_message_is_kept` `test_manners.Fixing.test_already_sent_is_said_and_asked` `test_manners.Fixing.test_same_sound_asks_him_to_write_it` `test_manners.Fixing.test_a_changed_time_replaces_the_reminder` `test_manners.Fixing.test_other_talk_is_not_a_correction`

### 23. When unsure, lay out the candidates
When several match, or none does but some are close, list the names so he can tap or say one; then carry on with the original request.
Tests: `test_manners.Choosing.test_not_found_offers_what_is_near` `test_manners.Choosing.test_answer_goes_back_into_the_whole_sentence` `test_manners.Choosing.test_none_of_them_keeps_the_task` `test_manners.Choosing.test_buttons_match_the_question` `test_manners.Choosing.test_something_else_is_not_an_answer`

### 24. Stop after repeated failure
If the same thing fails three times, stop, say where it is stuck, and offer three ways on: do it himself, type it, or try again.
Tests: `test_manners.GivingUp.test_stops_after_three_and_says_where`

### 25. Name how it ended
Done, partly done, stopped, needs you, or failed: exactly one of these, never a vague “OK”.
Tests: `test_manners.Endings.test_each_ending_has_its_own_name`

### 26. Stopping is not undoing
“Stop” ends what is being said and done now. It then says how far it got and what stays, and mentions “undo” only when that would work.
Tests: `test_manners.Endings.test_stopping_says_what_is_kept` `test_manners.Endings.test_nothing_done_yet_is_said_so` `test_manners.Window.test_stop_says_what_it_stopped`

### 27. Buttons and typing never fail silently
Typed text is cleared only once the service has it; otherwise it stays, with the reason. A button that had no effect says so. The mode shown is the one the service confirmed.
Tests: `test_manners.Window.test_typed_words_survive_a_failure` `test_manners.Window.test_a_button_that_failed_says_so` `test_manners.Window.test_mode_changes_only_when_the_service_says_so`

### 28. Stay out of the way
One second with the mouse on the ring opens it, no click needed, even if the hand is moving or it is busy. Just passing over it, or dragging it, does not. After × has folded it, the mouse has to leave and come back first. It can be pinned open. While folded it is only as big as the ring: it cannot be stretched, and the empty space around it does not count.
Tests: `test_manners.Window.test_opens_after_a_second_on_it_whatever_else_goes_on` `test_manners.Window.test_no_way_to_turn_hovering_off_by_accident` `test_manners.Window.test_the_folded_ring_never_stays_stretched`

### 29. First run: get one thing done
No wall of settings: one step at a time. When he has to click somewhere else, the guide comes back to the front by itself and goes on, so he never hunts for the window; if a restart is needed it restarts itself. Then it has him say a few sentences, and ticks only what was really heard and really done. A window is there as soon as it opens, never an empty desktop. The speech models arrive by themselves, with nothing to choose or press: when one address fails it moves to the next, and a file that does not match is never used; only when all of them fail does it say so in one sentence, and it keeps trying. The old model stays in use until the new one is complete and checked; a missing microphone or a wrong place is said too. Uninstalling asks first, and settings stay unless he says to delete them. A website certificate that cannot be trusted is always refused.
Tests: `test_mac_and_attention.OneGoTests.test_goes_through_all_three_then_restarts_by_itself` `test_guide_page.TickTests.test_what_does_not` `test_manners.FirstUse.test_the_guide_already_had_him_try` `test_install.DownloadTests.test_every_reason_is_said_in_plain_words` `test_install.DownloadTests.test_it_tries_again_by_itself` `test_install.MirrorTests.test_official_blocked` `test_install.MirrorTests.test_a_wrong_file_is_never_used` `test_install.MirrorTests.test_nothing_is_said_until_it_has_failed_for_a_while` `test_install.MirrorTests.test_the_old_model_works_until_the_new_one_is_complete_and_checked` `test_install.WhereItIsTests.test_the_page_can_say_all_of_it` `test_install.StartingPageTests.test_it_stands_alone` `test_install.WindowsInstallerTests.test_settings_go_only_when_someone_says_yes` `test_install.CertificateTests.test_a_self_made_certificate_is_refused` `test_install.CertificateTests.test_without_the_library_checking_stays_on`

### 30. Only send out agents that can be held
No running commands, no writing outside the given folder, no plug-ins; if one tries to run a command, it is stopped at once. An existing folder is confirmed first, and then the agent gets no web access.
Tests: `test_agents.Held.test_no_commands_no_plugins` `test_steward.Safe.test_running_a_command_is_stopped` `test_steward.Safe.test_existing_folder_is_asked_first_and_kept_offline`

### 31. One sentence to hand out, one to report
The conversation goes on right after handing out work; several working together report once, when all are done; when the user says “这两种” (these two) about something just discussed, that context goes along. If it failed, say why.
Tests: `test_steward.Hand.test_two_at_once` `test_steward.Hand.test_what_was_just_said_goes_along` `test_steward.Watch.test_why_it_failed`

### 32. Something else is not a yes
Asked “要关机吗” (shut down?), the answer “重启” (restart) does not mean yes to shutting down; “输入法怎么切换” (how do I switch the input method) is not text to type. When unsure, ask again; never do the other thing.
Tests: `test_spoken.Paper.test_everyday_phrases_on_both_computers`

### 33. Right after use, just keep talking
When something has just been done, a sum, a date or a volume change in the next sentence needs no wake word. Later on, such sentences are more likely meant for someone nearby and are left alone.
Tests: `test_spoken.Door.test_real_commands_get_in` `test_spoken.Door.test_people_nearby_stay_out`

### 34. What was heard clearly is not changed
A character is replaced only if it was unclear and sounds the same as a word just talked about or on screen. A different tone usually means a different name (张倩 and 张谦), so it takes far more doubt. A clear one stays, however similar. Names the user registered or taught are the exception.
Tests: `test_asr_context.Settle.test_unsure_and_same_sound` `test_asr_context.Settle.test_another_tone_is_another_name` `test_asr_context.Settle.test_heard_clearly_stays` `test_asr_accuracy.HomophoneTests.test_heard_clearly_stays_through_the_whole_chain` `test_heard.ServerTests.test_screen_name_never_replaces_finished_text`

### 35. Say what broke, and recover alone
Microphone unplugged, network down, quota used up: say which one it is. Once it is plugged in or connected again, carry on without a restart. A damaged settings file must not lose the key.
Tests: `test_sturdy.Causes.test_says_what_is_really_wrong` `test_sturdy.Sound.test_unplugged_microphone_is_said_and_comes_back` `test_sturdy.Files.test_a_damaged_settings_file_does_not_lose_the_key`

### 36. Quitting closes only itself
When it quits or updates, windows opened by voice stay open; agents it sent out stop with it and do not keep using quota in the background.
Tests: `test_cross_platform.MainRsTest.test_kill_per_platform`

### 37. A desktop switch counts only when it happened
Where the desktops can be counted, count them, switch, then check that the desktop really changed. At the end of the row, say there is none further; never say it got there. Right after a switch, “再往左” (further left) and “切回来” (switch back) mean desktops; if nothing was switched, “切回来” gets a plain “nothing to go back to” and nothing moves.
Tests: `test_short.Desks.test_counts_and_checks` `test_short.Desks.test_at_the_edge_it_says_so` `test_short.Desks.test_nothing_to_go_back_to`

### 38. Just the name is enough
A button, title or tab on screen, an open window, an installed app, a known website, a settings page: saying its name means the user wants it, no “点击” (click) needed. If several places carry the name, do not click blindly. Names that cannot be undone, such as delete, send, confirm, log out and pay, are not clicked from the name alone. The name of an app opens that app; a page title that happens to sound alike does not stand in for it.
Tests: `test_short.Names.test_just_the_name_is_enough` `test_short.Names.test_heavy_buttons_need_a_verb` `test_short.Names.test_an_app_beats_a_title_that_happens_to_sound_alike`

### 39. Not understood? Ask the model before asking the user
A short phrase the local rules do not know is first turned into one clear command by the model, then done locally; ask the user only when the model is unsure too. The model may not add closing, deleting, sending or paying that the user did not say. When the user did name an action or a thing, the model may not swap either. After some fifteen seconds without one step done, stop and ask a question that is easy to answer; a long job that is moving on is not cut.
Tests: `test_short.Meaning.test_model_first_then_local` `test_short.Meaning.test_never_puts_a_risky_word_in_his_mouth` `test_short.NotGettingAnywhere.test_a_bare_question_reaches_him` `test_short.NotGettingAnywhere.test_stops_and_asks_when_nothing_works` `test_short.NotGettingAnywhere.test_a_long_job_that_moves_on_is_not_cut` `test_named_things.Rewording.test_the_verb_and_the_name_stay`

### 40. Missing a permission? Say so
On a Mac without the Accessibility permission, the system blocks keys and clicks: say that this is what is missing and where to turn it on, instead of trying again and again.
Tests: `test_short.Access.test_says_permission_is_missing`

### 41. A named thing means that one only
Quitting, opening, ejecting or clicking a named app acts on that app, in that way, and never on whatever window is in front. Not quit yet is said as not quit yet. If the running copy comes from an installer disk, it says so and swaps only after a yes. Two disks with the same name: it asks which.
Tests: `test_named_things.Quit.test_an_app_without_a_window_is_quit_by_name` `test_named_things.Quit.test_saying_it_is_quitting_is_not_quitting` `test_named_things.Rewording.test_his_own_window_stays_open` `test_named_things.Open.test_a_copy_from_the_installer_disk_is_said_and_offered` `test_named_things.Open.test_swapping_quits_first_and_tells_the_truth` `test_named_things.Eject.test_two_alike_are_asked_about` `test_named_things.Eject.test_a_disk_in_use_says_by_what` `test_named_things.Click.test_opening_is_not_clicking`

### 42. What is in front decides what may be done
“清空” (clear) and “全部删除” (delete all) act only in an input box. In mail, photos or a whole document they would delete real things, so no local rule touches those. “保存” (save), “下一个” (next) and “暂停” (pause) also check first that there is something to save, switch or pause. Nothing is claimed that was not done, and on Linux an app that cannot be opened is not said to be open.
Tests: `test_ordinary.Destroys.test_clear_all_only_in_an_input_box` `test_ordinary.Destroys.test_clearing_a_page_is_not_clearing_a_box` `test_ordinary.Destroys.test_deleting_a_line_is_for_text` `test_ordinary.Claims.test_saved_only_where_something_is_saved` `test_ordinary.Claims.test_linux_does_not_say_opened_for_a_missing_app` `test_ordinary.WrongThing.test_next_is_not_tab_everywhere` `test_ordinary.WrongThing.test_video_keys_only_on_a_video`

### 43. Tokens used are told as they are
Numbers come from the provider's own reply. Calls without one are estimated separately and marked as estimates, or called unknown; the two are never mixed. Only numbers are kept, never words. No money is mentioned unless a price was entered, and it says that work handed to other agents is not included. It answers only when asked what it used itself; “一个 token 多少钱” (what does one token cost) goes to ordinary chat.
Tests: `test_usage.Counting.test_an_estimate_is_never_mixed_into_the_real_numbers` `test_usage.Counting.test_a_picture_nobody_counted_is_unknown_not_guessed` `test_usage.Counting.test_money_only_with_his_own_price` `test_usage.Keeping.test_no_words_and_no_key_on_disk` `test_usage.Asking.test_ordinary_questions_are_left_alone` `test_usage.Page.test_the_page_says_what_is_not_included`

### 44. What the computer plays is not a person talking
Words in a video do not count; someone talking over the video must still be heard. Compare with the sound the computer is playing: only while listening is on, never saved or sent, and it can be turned off. When unsure whether it is a person, treat it as one. On a Mac it runs only after the user turns it on, and only then may the system ask, once; without permission it behaves as if it were off, and says so.
Tests: `test_loopback.VideoTests.test_video_goes_and_the_person_stays` `test_loopback.VideoTests.test_someone_talks_while_the_computer_plays_into_headphones` `test_loopback.ServiceTests.test_playback_goes_no_further` `test_loopback.ServiceTests.test_a_person_goes_on` `test_loopback.ServiceTests.test_follows_the_microphone_and_can_be_turned_off` `test_loopback.CaptureTests.test_only_while_listening_and_nothing_is_left` `test_loopback.MacTests.test_records_only_while_something_else_plays` `test_loopback.MacTests.test_no_permission_means_nothing_happens` `test_loopback.ServiceTests.test_a_mac_asks_once_when_switched_on`

### 45. Installing one thing is not installing everything
“安装这个播放器，捆绑的都别装” (install this player, none of the bundled things) says two things: install the one, leave the others, and check that the ticks are gone before pressing install. A plain “别装” (don't install) or “先别装，我看看” (not yet, let me look) means nothing gets installed.
Tests: `test_spot.CartTests.test_each_clause_counts_on_its_own` `test_spot.CartTests.test_what_he_left_out_stays_out` `test_spot.CartTests.test_ticks_are_checked_before_a_bundle_is_installed`

### 46. No clicking back and forth
Once 「加入」 (add) has turned into 「移除」 (remove), it is added: do not forget and click it back, and never tell the model that a click that worked has failed. On, off, and on again never finishes: think it through first, and if it happens once more, stop and ask one short question instead of silently spending most of a minute. Clicking “下一步” (next) many times, adding five of something, or going back and forth because the user said so is carried through to the end. If two things were asked for and only one was clicked on, it is not done.
Tests: `test_circles.Stops.test_on_off_on_again_is_told_to_think_then_asked` `test_circles.Stops.test_thinking_it_over_still_gets_it_done` `test_circles.Stops.test_a_button_whose_word_turned_is_not_undone_by_mistake` `test_circles.Stops.test_he_may_still_take_it_back` `test_circles.Stops.test_two_asked_one_done_is_not_done` `test_circles.Stops.test_enough_or_not_counted_is_believed` `test_circles.LetsThrough.test_next_many_times` `test_circles.LetsThrough.test_only_the_page_number_far_away_changes` `test_circles.LetsThrough.test_adding_five` `test_circles.LetsThrough.test_he_asked_for_back_and_forth`

### 47. Know who is speaking; when unsure, carry on as before
With nobody enrolled, nothing changes. Enrolling takes one spoken sentence, “记住我的声音，我是…” (remember my voice, I am …), or three read from the settings page; only then does the voice model download by itself, and until it is there everything works as if nobody had enrolled. After that, turn away only what is clearly not to be heard: someone it does not know, or a person whose orders are set not to count, who did not call it by name. When it cannot tell who spoke, the usual rules apply; if it ever takes an enrolled person for a stranger, saying it again is enough. Nobody is locked out: "停" (stop), calling it by name, typing and clicking work for anyone. It keeps learning from later orders, but only phrases very close to the original enrolment, and learned phrases never become the standard, so another voice cannot drift in. Voiceprints stay on this computer, never reach the log, and are gone the moment a person is deleted. It is there to ignore videos and bystanders and is not a lock: a recording can fool it, and it does not replace the checks before an action.
Tests: `test_voices.Off.test_nobody_enrolled_changes_nothing` `test_voices.Who.test_unsure_is_the_same_as_today` `test_voices.Who.test_a_stranger_has_to_call_its_name` `test_voices.Who.test_stop_is_obeyed_from_anyone` `test_voices.Who.test_nobody_is_ever_locked_out` `test_voices.Off.test_the_model_is_fetched_only_when_somebody_enrols` `test_voices.ByMouth.test_a_voice_cannot_drift_towards_someone_else` `test_voices.ByMouth.test_a_deleted_person_does_not_come_back` `test_voices.Keeping.test_removing_one_leaves_the_others` `test_voices.Keeping.test_voiceprints_never_leave`

### 48. An answer has to fit the question
When it asks "to whom", "which one" or "what time" during a task, only words shaped like such an answer count; a line from a nearby video is not an answer just because one is awaited. When it asks what to write or say, anything counts. If an answer was not taken, saying it again is enough, and an enrolled voice it recognises may answer in any way.
Tests: `test_voices.Asked.test_answers_and_bystanders` `test_voices.Asked.test_saying_it_again_counts` `test_voices.Who.test_known_voice_may_answer_anything`

### 49. One more known word must not cost one more misheard sentence
Topic packs are off by default. Every word in them was tested: it is taken only if it is misheard today, comes out right once added, and does not harm ordinary speech. A command stays as heard; a pack may not turn it into something else. When adding a batch, everyday words and single characters are not taken, and the reason is shown.
Tests: `test_wordbook.PackTests.test_off_by_default_and_checked` `test_wordbook.PackTests.test_every_word_passed_the_exam` `test_wordbook.BatchTests.test_says_what_was_taken_and_why_not` `test_wordbook.PackTests.test_a_command_is_never_turned_into_another`

### 50. A taught word is written the way the user said
If every character was heard clearly, read the word back in the same words and save it. Anything less is not stored: open the text box with the closest spelling filled in, to be fixed and confirmed with Return. Never store silently and never guess. It can be undone at any time. When “记住……” (remember...) is followed by a fact, a preference or a reminder, it works as before.
Tests: `test_spell_word.TeachTests.test_ways_people_describe_characters` `test_spell_word.TeachTests.test_stored_at_once_only_with_solid_evidence` `test_spell_word.BrainTests.test_not_certain_ends_at_the_box` `test_spell_word.TeachTests.test_unclear_character_is_asked_not_guessed` `test_spell_word.TeachTests.test_other_remember_sentences_are_left_alone` `test_spell_word.BrainTests.test_teach_confirm_and_undo` `test_spell_word.HearingTests.test_teaching_is_never_taken_for_chatter`

### 51. Turn itself off only when it should; done wrongly, it seems to have gone deaf
Listening goes off in two cases only: the user said so, or the user chose an idle time in settings and it has really passed. Unless one was chosen, it keeps listening. Someone speaking, a task in progress or work handed to an agent all count as use, so it stays on; with hold-to-talk it was not listening all the time anyway, so nothing changes. “别听了” (stop listening), “把收音关掉” (turn listening off) and “你自己静音” (mute yourself) work at once. “休息吧” (take a rest), “退下吧” (you may go) and “静音” (mute) are common in videos and count only after its name, as in “电脑，你先休息吧” (computer, take a rest). A “休息吧” from a TV show, muting the computer, or turning off the microphone of a meeting app must never shut it. “把你自己关掉” (close yourself) and “自我关闭” (self-close) quit it completely; “关闭自己的账号” (close my own account) does not.
Tests: `test_rest.Rest.test_ways_to_say_stop_listening` `test_rest.Rest.test_tv_lines_and_other_things_do_not_shut_it` `test_rest.Rest.test_close_itself` `test_rest.Rest.test_idle_long_enough_turns_listening_off` `test_rest.Rest.test_only_offered_values_are_kept`

### 52. A key that toggles is pressed at most once
A key like Space pauses on one press and plays again on the next. First find out whether the video is playing, then decide whether to press: “暂停” (pause) when it is already paused, or “播放” (play) when it is already playing, presses nothing. For a video in a browser on a Mac, go by whether there is sound and whether the picture moves; for a few seconds after a pause the system still reports sound, so go by the picture alone. If a press is needed, press once, then look whether it worked. When the picture never moves (a lecture slide), go by the sound. If they say “暂停” again after hearing “已经停了”, that answer was wrong: look at the picture instead of repeating it. If that is unclear, tell the model it has already been pressed: look at the picture and click once, and do not press Space again. With the cursor in a text box, Space is typing, so do not press it.
Tests: `test_rest.WebVideo.test_pressed_once_and_never_guessed` `test_rest.WebVideo.test_right_after_pausing_the_system_still_says_it_plays` `test_rest.WebVideo.test_a_muted_video_can_be_paused` `test_rest.WebVideo.test_a_lecture_whose_picture_never_moves` `test_rest.WebVideo.test_the_helper_that_plays_for_safari_counts_as_safari` `test_rest.WebVideo.test_when_space_does_nothing_the_model_looks_and_is_told` `test_rest.WebVideo.test_space_is_not_typed_into_a_box` `test_rest.WebVideo.test_other_systems_are_untouched`

### 53. Sent away, it says one warm line and is then really quiet
“跟你没关系” (this has nothing to do with you), “你别吵” (be quiet, you), “没跟你说话” (I wasn't talking to you): if it is speaking it stops at once, answers with one short, understanding line (never hurt, preachy or a question), then makes no more sound and does not wait for a follow-up. Listening stays on: its name and clear commands work at once. Said again within a minute, it gets no words at all. It counts only when meant for it: it is speaking, has just done or said something, or was called by name. A “别吵了” (stop the noise) on TV is ignored as before. The model finds the line, with a limit of a second and a half; if it is late or unsuitable a ready-made one is used, never the same twice in a row. Ordinary chat has the same tone, but it never claims to be really sad or to have done something it has not. If the user wrote a tone of voice in settings, that wins.
Tests: `test_companion.Words.test_a_tv_line_is_left_alone` `test_companion.Words.test_meant_for_it` `test_companion.Words.test_words_to_write_down_are_not_about_it` `test_companion.Service.test_one_warm_line_then_really_quiet` `test_companion.Service.test_said_again_gets_no_words` `test_companion.Service.test_speaking_stops_at_once` `test_companion.Service.test_a_stranger_is_still_turned_away` `test_companion.Line.test_unfit_answers_are_replaced` `test_companion.Line.test_slow_or_broken_model_never_holds_it_up` `test_companion.Tone.test_his_own_style_reaches_the_chat`

### 54. Code only has to be right: read it back, then check it against the problem
The model writes the code; the program only makes sure it lands in the right place. Before writing, read what is in the code box now and show it to the model. Replace the whole content in one paste instead of typing it key by key (editors add brackets and indentation of their own, and the text ends up garbled). Then read it back: only if it matches is it written. If not, undo and try another way; if that fails too, say plainly that it was not written. Once it is in, do not call it done yet: have the model go through the problem once more and rewrite the whole thing if something is wrong, two such checks at most. On “不对” (that's wrong) or “写到里面去” (put it inside), compare what is in the box, what was written last time and the problem, instead of adding a few brackets. With the cursor outside the code box, Select All takes the whole page: notice that and click into the box first. Leave test-case boxes, password boxes and terminals alone. If the box holds other code of the user's own, ask before replacing it. Do not press Submit unless told to. After checking, say that it was checked, never that it is certainly right.
Tests: `test_editing.RealMistakes.test_finish_it_writes_the_whole_thing_once` `test_editing.RealMistakes.test_put_it_inside_replaces_instead_of_adding` `test_editing.RealMistakes.test_wrong_is_answered_by_comparing_not_by_adding_brackets` `test_editing.RealMistakes.test_the_same_code_again_is_not_a_fix` `test_editing.Checked.test_never_says_written_when_it_does_not_match` `test_editing.Checked.test_changed_by_the_editor_is_undone_and_tried_again` `test_editing.Checked.test_after_writing_it_goes_through_the_problem_once_more` `test_editing.Checked.test_checking_ends` `test_editing.Checked.test_a_check_that_never_came_back_is_not_claimed` `test_editing.Checked.test_a_problem_it_found_but_did_not_fix_is_told` `test_editing.RightPlace.test_outside_the_box_the_page_is_never_taken_for_code` `test_editing.RightPlace.test_single_line_boxes_and_test_cases_are_left_alone` `test_editing.RightPlace.test_in_a_terminal_nothing_is_copied` `test_editing.HisOwnCode.test_unrelated_code_is_not_wiped_without_asking` `test_editing.HisOwnCode.test_a_big_file_does_not_lose_its_other_half` `test_editing.HisOwnCode.test_only_when_he_asked_for_code` `test_editing.HisOwnCode.test_submit_is_his_to_press`

### 55. The ring stays in sight; hiding it is the user's choice
Someone new who sees the ring vanish has no idea where it went. On all three systems it is always visible by default, also when listening is off: it turns gray, and one click turns listening back on. The same goes for people who upgrade and never chose. It hides after listening is turned off only if the user picked “关掉收音时把圆环藏起来” (hide the ring when listening is off) in settings or at the end of the guide. The switch works at once, and next to it is how to call the ring back. While hidden it comes out by itself when there is something to do or say; it does not hide with the mouse on it or in the middle of a task.
Tests: `test_manners.Ring.test_stays_unless_he_chose_to_hide_it` `test_manners.Ring.test_the_choice_works_at_once_both_ways` `test_manners.Ring.test_not_while_in_use` `test_manners.Ring.test_kept_like_other_preferences` `test_manners.Ring.test_says_how_to_call_it_back` `test_guide_page.RingTests.test_the_switch_saves_at_once`

### 56. A long job runs to the end the user named
Installing something, filling in a form, tidying files, several instructions in one go, or “until …”: these are long jobs. One small step is not the end: before saying it is done, look at a fresh screenshot and check that the end has really been reached. When a button such as Next, Save or Finish is what moves things forward, press it as soon as the step is ready; the same button may be pressed on every page and is not a repeat. If the next step has not appeared, wait: the screen is watched locally, and work resumes the moment it changes or the user speaks. How closely the screen is streamed depends on the job. When time matters (watching for pop-ups, games) pictures go to the model in a row, it is asked the moment something moves, and asked again if something new pops up while it is thinking. While installing or downloading, a few pictures go now and then. An ordinary form only needs a screenshot, taken once the page has settled. The model can change this itself, and the program turns it up when something flashed by unseen. A brief network drop, or an answer without any action, does not end the job. A moving progress bar means keep waiting; only after three minutes without anything happening does it stop and say so. What the user says along the way is an instruction within this job: do it, then carry on; where it differs from what was said before, the later words win for the rest of the job. Only a call to stop ends it. After a stop, “continue” picks the long job up again instead of looking only at the latest sentence. It remembers every step from the start and does not begin again, and it does not keep reopening an app that did not help twice. Saying what it plans to do is not doing it. One-sentence requests work as before: do it and finish.
Tests: `test_longjob.Which.test_which_jobs_last` `test_longjob.Lasting.test_the_same_button_every_round` `test_longjob.Lasting.test_a_small_step_done_is_not_the_end` `test_longjob.Lasting.test_everyday_jobs_reach_the_result` `test_longjob.Lasting.test_waits_for_the_next_round` `test_longjob.Lasting.test_a_moving_bar_is_not_stuck` `test_longjob.Lasting.test_says_so_when_nothing_happens` `test_longjob.Lasting.test_a_cue_is_done_and_the_job_goes_on` `test_longjob.Lasting.test_what_he_said_later_keeps_winning` `test_longjob.Lasting.test_saying_the_plan_is_not_doing_it` `test_longjob.Lasting.test_remembers_what_it_did_from_the_start` `test_longjob.Lasting.test_opening_the_same_thing_over_and_over_ends` `test_longjob.Lasting.test_talking_without_doing_does_not_end_it` `test_longjob.Lasting.test_a_network_blip_does_not_end_it` `test_longjob.Lasting.test_something_new_while_thinking_is_asked_again` `test_longjob.Lasting.test_the_model_sees_what_happened_in_between` `test_longjob.Lasting.test_the_big_picture_is_never_older_than_the_film` `test_longjob.Lasting.test_stop_still_stops` `test_longjob.Lasting.test_go_on_picks_it_up` `test_longjob.Lasting.test_a_short_job_is_as_quick_as_before` `test_longjob.Lasting.test_only_jobs_that_need_it_get_the_stream` `test_longjob.Lasting.test_the_model_can_change_the_stream` `test_longjob.Lasting.test_missing_something_turns_the_stream_up` `test_longjob.Lasting.test_the_short_instructions_keep_the_safety_lines` `test_longjob.Lasting.test_reads_the_screen_when_it_keeps_waiting`

### 57. A line is one stroke, and a failed one is not drawn again unchanged
Slopes, zigzags and curves are drawn in one stroke with the button held down; a curve needs only a few key points and the program makes it smooth. A stroke that has just failed is not repeated as it was: read what the page says, measure again and draw a different one, without being shown the old coordinates. Dragging file after file to the same place does not count as repeating.
Tests: `test_longjob.Lasting.test_the_same_stroke_is_not_drawn_again` `test_stroke.Stroke.test_two_points_stay_a_plain_drag` `test_stroke.Stroke.test_more_points_are_one_stroke` `test_stroke.Stroke.test_a_curve_goes_through_its_points_smoothly` `test_stroke.Stroke.test_it_passes_every_corner_in_small_steps` `test_stroke.Stroke.test_the_mac_really_holds_the_button_all_the_way`

### 58. Lock on to a moving thing before clicking it, and a progress report is not the end
When several identical things keep changing places, looking at a picture now and then is guesswork. Once it is clear which one matters, the program follows it frame by frame on this computer, at no extra token cost, and clicks only after it has stopped; if it was lost or the answer is uncertain, it says so instead of guessing. "Round 5 begins" reports a step and must not end the job.
Tests: `test_follow.Following.test_among_look_alikes` `test_follow.Following.test_starts_from_what_the_model_saw` `test_follow.Following.test_gone_is_lost` `test_follow.InTheJob.test_asked_again_only_once_it_stops_and_told_where` `test_follow.InTheJob.test_a_progress_report_is_not_the_end`

### 59. While working, hear that one window only, and never take it for a command
Listening exercises, meetings, following a narrator: the sound is taken straight from the app being operated, not through the microphone, so other apps and a video playing nearby cannot get in. Tabs of one browser cannot be told apart; they all count as that app. What is heard is turned into text on this computer and is only content, like the text on the screen: it is not the user speaking and cannot make the assistant pay, send or delete anything. Meanwhile the microphone keeps ignoring what the computer plays; what the user says is still a command, and is recognized first. It listens only during a long job, and only when the job needs it; normally it follows the front window, and after the model writes listen on it stays with that one. It stops as soon as the job ends, the user says stop, or listening is turned off; the sound is neither kept nor uploaded. When it cannot hear, it says why and does not guess what was said. On a Mac without permission to record system audio the feature is simply not there, and it never asks on its own.
Tests: `test_ear.Service.test_hears_that_app_only_and_never_as_the_user` `test_ear.Service.test_the_microphone_keeps_ignoring_playback_meanwhile` `test_ear.Service.test_stops_by_itself_when_nobody_asks` `test_ear.Service.test_nothing_is_heard_while_listening_is_off` `test_ear.Service.test_his_words_are_recognized_first` `test_ear.Service.test_says_why_when_it_cannot` `test_ear.Job.test_what_the_window_says_reaches_the_model_as_content` `test_ear.Job.test_fenced_like_what_is_on_the_screen` `test_ear.Job.test_only_when_the_job_needs_it` `test_ear.Job.test_the_model_can_turn_it_on_and_off` `test_ear.Job.test_follows_the_front_window_unless_told_to_stay` `test_ear.Job.test_off_when_he_says_stop` `test_ear.Job.test_says_so_when_it_cannot_hear` `test_ear.Mac.test_without_permission_it_never_asks` `test_ear.Mac.test_helpers_count_other_apps_and_ourselves_do_not` `test_ear.Linux.test_only_that_apps_stream` `test_ear.Windows.test_asks_for_that_process_and_its_children`

### 60. Look before acting, do not stop halfway, wait for a nod on what matters
However the user phrases it, a step that ends with "still preparing" or "not there yet" is not the end: carry on to the result instead of waiting to be pushed. While waiting, when the words on screen change ("please choose"), look again at once whether it is time to act. If a file is named "February" and is about to go into "January", stop and look once more before dropping it; before finishing, go over what went where one by one. A spot that is slightly off lands on the nearest thing; pointing at empty space means looking again; a background that is brighter in places is not mistaken for an object. When one round goes wrong it does not stop to ask "shall I start over?" but carries on with what was asked; nor does it press "quit" or "play again" to get a second go — that is the user's call. What the user said to press once is not pressed again once it worked. Submitting, sending, paying, deleting and anything else that cannot be undone: once it has asked, it waits for the user's answer and never treats that as unfinished work to push through.
Tests: `test_longjob.Lasting.test_a_job_that_turns_out_long` `test_longjob.Lasting.test_a_slow_start_does_not_end_it` `test_longjob.Lasting.test_waiting_for_a_nod_is_not_his_turn` `test_longjob.Lasting.test_does_not_quit_and_start_over` `test_longjob.Lasting.test_quitting_is_fine_when_he_said_so` `test_longjob.Lasting.test_goes_over_what_went_where` `test_longjob.Lasting.test_is_told_again_when_the_words_change` `test_aim.AimTests.test_name_says_where_it_belongs` `test_follow.Following.test_pointing_a_little_off` `test_follow.Following.test_uneven_light_is_not_the_thing` `test_follow.Following.test_one_still_moving_is_not_settled`

### 61. When it is time to think, stop and let the cloud model think properly
The computer itself does two things: notice that it is time to think, and carry out what was decided. For a job of several steps, the rules on the screen are read and understood before the first move and kept in mind to the end. When the same spot is about to be clicked a second time, a few steps in a row had no effect, something went wrong, several waits brought nothing, or the job is about to be called done, the pictures from before and after, the steps taken and the user's own words go to the cloud model with thinking switched on: why it did not work, what to do next, whether another click makes sense. If it says another click is useless, there is no other click; the approach changes. If the rules are tricky, every step is thought through; if speed matters, it thinks while working instead of stopping. One round of thinking takes roughly four to fifteen seconds. If thinking fails, work goes on as usual; small jobs of one or two steps do not stop to think and stay as quick as before; saying stop while it thinks stops it at once.
Tests: `test_ponder.Working.test_reads_the_rules_first_and_keeps_them` `test_ponder.Working.test_same_spot_again_is_judged_by_the_model` `test_ponder.Working.test_same_button_that_works_is_not_asked_every_time` `test_ponder.Working.test_done_is_checked_against_what_he_asked` `test_ponder.Working.test_each_step_is_thought_over_when_the_rules_need_it` `test_ponder.Working.test_short_jobs_do_not_stop_to_think` `test_ponder.Reading.test_rules_seen_once_are_kept` `test_ponder.Reading.test_he_can_stop_it_while_it_thinks` `test_ponder.Reading.test_a_failed_think_changes_nothing`

### 62. The model must really see images, and it says so at once if it cannot
Before a model is saved it gets a question about a picture: four blocks of colour, and only the right colours count. Speech models and text-only models cannot answer; the page then says the model cannot be used and asks for a multimodal one, nothing is saved, and the one that worked stays. A wrong key, a network problem or a model that does not exist is reported as what it is, not blamed on the model. A model changed directly in the configuration file or by switching profiles is asked once too, and the ring says so if it fails. When the app only speaks for an external agent it needs no eyes, so there is no question.
Tests: `test_model_exam.Exam.test_one_that_sees_passes` `test_model_exam.Exam.test_voice_and_text_models_are_turned_down` `test_model_exam.Exam.test_other_trouble_is_not_blamed_on_the_model` `test_model_exam.Exam.test_a_slip_gets_a_second_chance` `test_model_exam.Service.test_the_test_button_asks_about_a_picture` `test_model_exam.Service.test_the_one_in_use_is_checked_once`

### 63. Stray words do not break a job, a guess does not close a window, and what is on is not clicked off
During a long job, a sentence it hears stops the work only if the words really mean stop. What the window it is listening to says itself is not taken as the user's words. When a sentence was unclear and the command is a guess, it asks before closing a window, quitting an app or deleting anything. A button that reads "Sound on" shows how things are now, so it is not clicked again. A button that would end the whole thing early ("End and score") is held back unless the user asked to end; if it still wants the button after another look, it may click it. "Next level starts in a few seconds" means the job is not finished, so it carries on.
Tests: `test_stray_words.StrayWords.test_words_drifting_by_do_not_end_a_long_job` `test_stray_words.StrayWords.test_what_the_window_says_is_not_his_order` `test_stray_words.StrayWords.test_a_guess_never_closes_his_window` `test_stray_words.StrayWords.test_what_is_on_is_not_clicked_off` `test_stray_words.StrayWords.test_does_not_end_the_whole_thing_early` `test_stray_words.StrayWords.test_waiting_for_the_next_one_is_not_done`

### 64. A job in the window in front stays in that window
"Finish this form" or "play the game on this page" means everything needed is right there. It does not switch to another window, open another app, or click the row of tabs and window buttons at the top of the browser. If it ends up somewhere else, it switches back before doing anything more. If that window or page is gone, it stops and says so instead of clicking around in other apps. When the user asks to copy something elsewhere, look something up or download something, it goes there as usual.
Tests: `test_stay_here.StayHere.test_the_page_is_gone_so_it_stops` `test_stay_here.StayHere.test_it_comes_back_when_it_wandered_off` `test_stay_here.StayHere.test_it_does_not_leave_or_touch_the_tabs` `test_stay_here.StayHere.test_a_page_that_renames_itself_is_still_here` `test_stay_here.StayHere.test_jobs_across_windows_go_where_they_need_to`

### 65. The user has their mouse, it has its own
During a long job in one window, clicks, drags, scrolling and typing go straight to that window. The user's pointer does not move, the window they are using stays in front, and the clipboard is left alone. If they cover the window with another one, it still sees its window and carries on; if they start using that same window, it gives way. A few things only accept the real mouse, such as dragging a file in a web page. For those it waits until the user's hands are still, borrows the mouse once and puts their window back in front; if they never stop, it does not do that step and says so. The line in the floating window that says what it is doing stays still for a moment before it changes.
Tests: `test_stay_here.StayHere.test_he_works_elsewhere_and_it_carries_on` `test_own_mouse_mac.OwnMouseMac.test_he_keeps_his_mouse` `test_own_mouse_mac.OwnMouseMac.test_two_people_two_windows` `test_own_mouse_mac.OwnMouseMac.test_a_drag_the_page_ignored_borrows_his_mouse_politely` `test_floating_ui.FloatingUiHooksTest.test_words_hold_still_while_it_works`

### 66. Forms are a basic skill: say it the way you would say it
With a form on screen, "the name is Alice, e-mail alice at gmail dot com" is enough. There is no fixed wording, and no screenshot is sent to the model. It reads the box back to check, says what it filled in and asks for the next one. "Write it again", "no, it's Bob", letters spelled one by one, "skip" and "clear" all mean the box it has just filled; anything else is treated as a separate request. If an answer does not look right for that box, such as "five years of experience" for a website, it looks for the box it fits and asks if there is none. It does not type it anyway. A box with no name takes the text beside it. Passwords, codes and card numbers are typed by the user: it only puts the cursor there, and never writes, says or keeps them. It submits only when told to, and then says what the page answered.
Tests: `test_form_talk.TalkTests.test_what_really_happened` `test_form_talk.AnswerTests.test_wrong_shape_is_never_written` `test_form_talk.TalkTests.test_reads_back_and_tries_again` `test_form_talk.TalkTests.test_password_is_his` `test_form_talk.TalkTests.test_sends_only_when_told` `test_form_talk.TalkTests.test_submit_says_what_happened` `test_form_talk.HearTests.test_not_a_form`

### 67. Once means once, and done means done
"Scroll that list down a bit" scrolls once, in the part the user named; "back up" right after means the same part, and at the end of the list it says so. After filling one box or clicking a button called by its name, it finishes as soon as this computer can check the result, without another round to the model. If it cannot check, if more was asked, or if the page says something like "please sign in first", it looks again.
Tests: `test_quick.ScrollTests.test_named_panel_is_scrolled_once_without_the_model` `test_quick.ScrollTests.test_next_one_goes_on_in_the_same_panel` `test_quick.ScrollTests.test_at_the_end_it_says_so` `test_quick.DoneTests.test_typed_and_read_back_is_enough` `test_quick.DoneTests.test_a_refusal_on_screen_is_looked_at`

### 68. A special word is remembered after one use, and it searches for exactly what was said
"搜索 xiranya.cn" searches for xiranya.cn: "搜索" (search) is the instruction, not part of the text. An address read aloud works too: "西雅亚点 C N" (…dot C N) is the kept xiranya.cn, and if two kept addresses sound alike it does not guess. A page it has just opened is not opened a second time. Words no dictionary has, such as names spelled in pinyin and web addresses, are kept once the user has typed them. If the word had just been said and misheard, the misheard form is kept with it, so saying it next time gives the right word. A spoken name is also kept if it stands on its own on screen, letter for letter, and the request worked. Ordinary words and pieces of a title are not kept, and everyday speech that happens to sound the same is left alone. The settings page lists every kept word and can delete it, and nothing is kept automatically when learning is switched off. What the user is watching or playing right now soon changes, so it does not count as a lasting memory.
Tests: `test_heard.LearnTests.test_special_word_typed_once` `test_heard.SpeltTests.test_said_then_typed` `test_heard.SpeltTests.test_next_time_it_is_right` `test_heard.LearnTests.test_name_read_on_screen_is_kept` `test_personal.LearnTests.test_passing_things_are_not_facts` `test_sort_search.SearchHereTests.test_goods_here_questions_on_the_web` `test_heard.SpeltTests.test_an_address_read_aloud` `test_quick.OpenOnceTests.test_a_page_just_opened_is_not_opened_again`

### 69. The name the user gives it is its name
Say "以后你就叫小鱼" (from now on you are Xiaoyu) and it changes on the spot and answers with the new name; "改回原来的名字" (go back to your old name) undoes it, and the settings page can change or clear it too. It takes effect at once, without a restart, and is still there after one. Calling the new name works just like calling "仓颉", and "仓颉" and "电脑" still work. The name is matched by sound, so a homophone in the transcript counts; only a call at the start of a sentence counts, and words in the middle are never changed. A name that is too short, that turns up in everyday talk, or that belongs to an app is turned down with the reason, and it asks for another. "以后叫我小鱼" is what the user wants to be called, and "把这个改名叫小鱼" renames a file; neither counts. Until the user gives it a name, nothing is different.
Tests: `test_callname.Saying.test_ways_to_rename_it` `test_callname.Saying.test_other_things_called_that_are_left_alone` `test_callname.Saying.test_back_to_the_old_name` `test_callname.Calling.test_same_as_the_first_name` `test_callname.Calling.test_everywhere_the_name_counts` `test_callname.Calling.test_only_at_the_start_and_only_when_calling` `test_callname.Unnamed.test_nothing_changes_until_he_renames_it` `test_callname.Fitting.test_good_names_pass_and_bad_ones_say_why` `test_callname.Service.test_named_on_the_spot` `test_callname.Brain.test_the_other_process_follows_at_once`

### 70. It remembers what the user usually does, so half a sentence is enough
What the user often opens, who they often message, where they usually search and whether they watch videos full screen are counted from things that really got done, on this computer, without asking a model. Things that failed, were interrupted or were followed by "that's wrong" do not count, nor do stray speech, long jobs and tests; after a correction, the corrected one counts. It is a habit only after enough times, on more than one day, and recently; it fades when the user stops. "老样子" (the usual), "打开平时那个" (open the one I normally use) or "老样子搜一下猫" (search for cats, the usual way) does the most common one, and the reply starts by saying it is the usual. If several fit, it offers two or three to pick from; if it does not know yet, it says so. When the user says it guessed wrong, it does not guess that again at that time of day. It keeps only names, times and which app was in front. It never keeps passwords or ID numbers, message text, search words or what went into a form. A guessed receiver is always asked about first, "the usual" never counts as a yes to a pending confirmation, and it never acts unless spoken to. The settings page shows every entry and can change or delete it, "忘掉我的习惯" (forget my habits) clears them all, and with learning switched off nothing is counted or used.
Tests: `test_habits.LearnTests.test_only_what_really_worked_counts` `test_habits.LearnTests.test_taken_back_does_not_count` `test_habits.CountTests.test_enough_and_recent` `test_habits.UseTests.test_the_usual_is_done_and_said` `test_habits.UseTests.test_no_habits_yet_says_so` `test_habits.UseTests.test_not_sure_asks_with_choices` `test_habits.UseTests.test_a_correction_is_remembered` `test_habits.LearnTests.test_switched_off_nothing_is_kept_or_used` `test_habits.GuardTests.test_one_sentence_clears_it` `test_habits.DeedTests.test_contents_are_never_kept` `test_habits.GuardTests.test_a_guessed_receiver_is_always_asked` `test_habits.GuardTests.test_the_usual_is_never_a_yes` `test_habits.GuardTests.test_never_acts_on_its_own`

### 71. It reads the text on a Linux screen too
Windows and macOS come with text recognition and Linux does not, so a small model is downloaded (6.3 MB; if the official address cannot be reached it uses ModelScope, and every file is checked). It runs on this computer and the picture is not sent anywhere. When the coordinates are off, the click still lands on the words; afterwards it can tell whether the words changed; dropdowns and buttons are found the same way as on the other two systems. The model is fetched quietly after speech is ready, so the first sentence never waits for it. While it is missing, when nothing can be read, or on a weak computer (fewer than two cores, or under 3 GB of memory), everything works as it did before, with no error and no waiting. It runs in a small low-priority process of its own that closes after ten minutes without use and gives its memory back. Before a screenshot, the pointer we draw ourselves moves out of the way so it does not cover the words just clicked.
Tests: `test_linux_ocr.ReadTests.test_words_and_places` `test_linux_ocr.ReadTests.test_the_aimer_can_use_it` `test_linux_ocr.ReadTests.test_only_the_changed_part_of_the_screen_is_searched` `test_linux_ocr.ServeTests.test_no_models_says_so_and_ends` `test_linux_ocr.LaterTests.test_works_as_before_until_the_models_are_here` `test_linux_ocr.LaterTests.test_a_weak_computer_does_without` `test_linux_ocr.LaterTests.test_other_systems_do_not_need_it` `test_linux_ocr.ShotTests.test_our_cursor_steps_aside_before_the_picture` `test_linux_ocr.DownloadTests.test_official_blocked_then_the_other_one_and_checked` `test_linux_ocr.DownloadTests.test_speech_never_waits_for_it` `test_own_mouse_linux.Threads.test_told_that_several_threads_will_use_it_before_anything_else`
