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
Other people talking, sound from a video, half a sentence out of nowhere: no answer, and no "I didn't catch that".
Tests: `test_converse.TalkTests.test_background_speech_stays_silent` `test_heard.LearnTests.test_noise_never_opens_the_box`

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
Do not write into existing files, do not select all and overwrite, do not save unasked, leave unsent drafts alone.
Tests: `test_finder.KeepUserFiles.test_never_wipes_or_overwrites` `test_chat.SendTests.test_draft_is_left_alone`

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
If interrupted while speaking, stop and listen first.
Tests: `test_barge_in.HushTests.test_quiet_at_once_then_stops_for_real` `test_barge_in.YieldTests.test_waits_until_you_finish`
