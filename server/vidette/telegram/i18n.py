"""Everything the bot says, one catalog per language (`notifications.telegram.language`).

English is the reference text; every other catalog has the same keys and the same
`{placeholders}` (a test holds them to it). The code never writes a user-facing phrase
itself: it asks for a key, `t("digest.no_alerts")`, and `n("n.clips", 3)` for a count with
its noun in the language's plural form ("3 clips", «3 ролика»). Forms are separated by
`|`: one|other in English, one|few|many in Russian.

The language is process-wide (one bot per server): `use()` is called when the bot, the
runtime or a command-line tool reads its config. Free text a model writes (the judge's
description, deep analysis, the assistant's answers) follows the same setting through
the prompt (`model_language`), not through this catalog.
"""

from __future__ import annotations

from typing import Literal, get_args

Language = Literal["en", "ru"]
LANGUAGES: tuple[str, ...] = get_args(Language)
MODEL_LANGUAGE: dict[str, str] = {"en": "English", "ru": "Russian"}

EN: dict[str, str] = {
    # answers and buttons under an alert
    "answer.right": "right",
    "answer.wrong": "false alarm",
    "answer.unsure": "not sure",
    "answer.ours": "one of us",
    "answer.marked": "marked",
    "kb.right": "👍 right",
    "kb.wrong": "👎 false alarm",
    "kb.unsure_done": "🤷 not sure",
    "kb.who": "Who is it?",
    "kb.no_reason": "No reason",
    "kb.face": "Face {n}: {word}",
    "kb.back": "← Back",
    "kb.ours": "One of us: {name}",
    "kb.familiar": "Familiar: {name}",
    "kb.new_familiar": "New familiar…",
    "kb.new_identity": "New identity…",
    "kb.stranger": "Stranger",
    "kb.undo_face": "Take it back",
    "kb.other_cameras": "📹 Other cameras",
    "kb.whole_clip": "🎞 Whole clip · {span}",
    "kb.cal_undo": "↩️ Undo",
    "kb.cal_undo_n": "↩️ {n}",
    "face.small": "small",
    "face.unknown": "unknown",
    # why 👎: the reasons (vidette.telegram.reasons)
    "reason.passing.button": "Passers-by",
    "reason.passing.short": "passers-by",
    "reason.car_use.button": "Got into a car, theirs",
    "reason.car_use.short": "their own car",
    "reason.ours.button": "Ours",
    "reason.ours.short": "ours",
    "reason.animal.button": "An animal",
    "reason.animal.short": "animal",
    "reason.vehicle.button": "A car drove past",
    "reason.vehicle.short": "a car",
    "reason.light.button": "Light, shadow, rain",
    "reason.light.short": "light, shadow",
    "reason.stalled.button": "The recording froze",
    "reason.stalled.short": "recording froze",
    "reason.camera.button": "Wrong camera",
    "reason.camera.short": "wrong camera",
    "reason.unimportant.button": "Right, but not needed",
    "reason.unimportant.short": "not needed",
    "reason.other.button": "Other: I'll write",
    "reason.other.short": "other",
    # who was seen
    "who.small_face": "small face",
    "who.stranger": "stranger",
    "who.named": "{name} (#{id})",
    "who.suspicious": "⚠️ suspicious #{id}",
    "who.stranger_n": "stranger #{id}",
    "who.small_suffix": " (small face)",
    "who.small_suffix_many": " (small faces)",
    "who.first_time": "first time",
    "who.nth_today": "{nth} time today",
    "who.nth_over_days": "{nth} time in {days}",
    "who.cameras_hour": " ({cameras} within the hour)",
    "who.joined": "{who}, {count}",
    "who.no_people": "no people in view",
    "who.unchecked": "faces not checked",
    "who.ours_named": "one of us: {names}",
    "who.ours_named_many": "our people: {names}",
    "who.ours_one": "one of us",
    "who.ours_many": "our people",
    "who.familiar_named": "familiar: {names}",
    "who.familiar_one": "familiar",
    "who.familiar_many": "familiar people",
    "who.and": " and ",
    "who.no_face": "no face found",
    "who.raised": " · level raised: not the first visit",
    # the alert
    "alert.test": "🧪 <b>Channel test</b> (a real clip, the real judge)",
    "alert.test_mode": "🧪 Test mode until {time}",
    "alert.title": "{icon} <b>Alert: {level}</b>",
    "alert.not_alert": "🔔 <b>An event, not an alert</b>",
    "alert.more_here": "More on this camera: {n}",
    "alert.upgrade": "⬆️ <b>Level raised: {level}</b>",
    "alert.no_description": "no description",
    "alert.no_verdict": "No verdict: {why}",
    "alert.judge_unsure": "The judge is not sure: {why}",
    "alert.presence": "Stood still at one place for about {minutes} min, since {since}",
    "alert.vehicle": "Our vehicle: {name}",
    "alert.vehicle_stranger": "Our vehicle: {name} · the person is not recognised as one of us",
    "alert.vehicle_household": "Our vehicle: {name} · one of us",
    "alert.label_failed": "Your rating is kept, but this clip did not go into the training set.",
    "alert.frames_failed": " The frames were not sent.",
    "alert.late": "⏳ Sent late: Telegram could not be reached at {time}.",
    "late.dropped_one": "⏳ The alert at {time} was not sent: Telegram could not be "
    "reached for too long. /status shows the day.",
    "late.dropped_many": "⏳ {alerts} from {first} to {last} were not sent: Telegram "
    "could not be reached for too long. /status shows the day.",
    "note.early": "From the first seconds of the recording; the whole clip will follow in "
    "this message.",
    "note.clip_not_alert": "Checked against the whole clip: not an alert.",
    "note.clip_unjudged": "The judge did not rate the whole clip; the alert is from the first "
    "seconds.",
    "note.clip_refined": "Checked against the whole clip.",
    "video.too_big_whole": "🎞 The whole clip is {mb} MB, over the limit: ",
    "video.too_big": "🎞 The clip is {mb} MB, over the limit: ",
    "video.watch_home": "watch at home",
    "video.watch_app": "watch in Vidette",
    "video.whole_gone": "The whole clip is no longer kept.",
    "why.no_verdict": "Without the test this would have gone to the digest: the judge gave "
    "no verdict.",
    "why.not_alert": "Without the test this would have gone to the digest: the judge does not "
    "think it is an alert.",
    "why.quiet": "Without the test this would have gone to the digest: quiet is on.",
    "why.known": "Without the test this would have gone to the digest: only our own people "
    "were recognized.",
    "why.plain": "Without the test this would have gone to the digest.",
    "why.calibrated": "Without the test this would have gone to the digest: your 👍/👎 made "
    "this quieter (/tuning).",
    "level.by_policy": "by the policy",
    "level.none": "none",
    "scenario.quiet": "quiet",
    "scenario.other": "other",
    # marks
    "mark.done": "✅ Marked: {word}",
    "mark.ours_person": "one of us ({name})",
    "face.undone": "↩️ The decision about the face was taken back",
    "face.number": " (#{id})",
    "face.stranger": "stranger{number}",
    "face.unsure": "not sure",
    "face.familiar_named": "familiar “{name}”{number}",
    "face.familiar": "familiar{number}",
    "face.suspicious": "suspicious{number}",
    "face.identity": "identity #{id}",
    "face.identity_named": " “{name}”",
    "face.ours": "one of us",
    "face.ours_named": "one of us: {name}",
    # timing
    "span.seconds": "{n} s",
    "latency.title": "⏱ <b>Where the time went</b>",
    "latency.from_person": "From the person in view to the alert: {span}",
    "latency.from_frame": "From the first frame to the alert: {span}",
    "stage.requested": "camera woke up",
    "stage.motion": "motion",
    "stage.first_frame": "first frame",
    "stage.person_seen": "person in view",
    "stage.early": "first seconds recorded",
    "stage.early_picked_up": "the server took them",
    "stage.early_judge_started": "the judge started",
    "stage.early_judge_finished": "the judge answered",
    "stage.closed": "clip ready",
    "stage.picked_up": "the server took the clip",
    "stage.judge_started": "the judge started",
    "stage.judge_finished": "the judge answered",
    "stage.sent": "alert sent",
    "stream.interrupted": "The recording paused",
    "stream.up_to": "up to {n} s",
    # the other cameras
    "place.left": "left",
    "place.right": "right",
    "place.top": "top",
    "place.bottom": "bottom",
    "place.centre": "in the middle",
    "mosaic.title": "📹 <b>All cameras, {start}–{end}</b>",
    "mosaic.place": "{place}: {name}",
    "mosaic.approximate": "{names}: approximate time, this camera delivers its recording "
    "late and its picture may lag behind the others",
    "mosaic.none": "📹 Around {time} the other cameras recorded nothing.",
    "mosaic.failed": "Could not stitch the video.",
    "mosaic.part": "Part {n} of {total}",
    "kb.alarm_on": "🚨 Switch the alarm on",
    "kb.alarm_off": "⏹ Switch the alarm off",
    "kb.alarm_yes": "✅ Yes, switch it on",
    "kb.alarm_cancel": "Cancel",
    "status.alarm_on": "🚨 The alarm is on since {time} ({who})",
    "status.alarm_off": "🔇 The alarm is off (siren and light: {cameras})",
    "alarm.someone": "someone",
    "alarm.camera_failed": "⚠️ {camera}: {why}",
    "alarm.nothing_worked": "No camera switched on.",
    "alarm.on": "🚨 <b>The alarm is on</b>: {who}, {time}. Siren and light on {cameras}, until "
    "someone switches them off.",
    "alarm.off": "✅ <b>The alarm is off</b>: {who}, {time}. It was on for {minutes} min.",
    "alarm.confirm": "🚨 Switch the siren and the light on, on {cameras}? They stay on until "
    "someone switches them off.",
    "alarm.cancelled": "The alarm was not switched on.",
    "alarm.toast_confirm": "Confirm in the message below",
    "alarm.toast_on": "The alarm is on",
    "alarm.toast_failed": "The cameras did not answer: the alarm did not switch on",
    "alarm.toast_already_on": "The alarm is on already",
    "alarm.toast_already_off": "The alarm is off already",
    "alarm.toast_off": "The alarm is off",
    "alarm.remind": "🚨 The alarm is still on: since {time} ({who}), {minutes} min.",
    "alarm.restarted": "🚨 The alarm is on since {time} ({who}). Vidette restarted; the cameras "
    "were told again.",
    "alarm.why_unreachable": "the camera does not answer",
    "alarm.why_login": "the camera refused the login",
    "alarm.why_unsupported": "the camera cannot do that",
    "alarm.why_refused": "the camera refused",
    "whole.caption": "📹 {cameras}, {span}: the whole time a person was in view, with no "
    "break longer than a minute",
    "whole.cut": "only {minutes} min of it, around the alert",
    "whole.skipped": "skipped {spans}: no clip (the camera records on motion; someone "
    "standing still does not start it)",
    "whole.skipped_all": "skipped {spans}: no camera has a clip (they record on motion; "
    "someone standing still does not start it)",
    "whole.silent": "no sound: these clips were recorded without it",
    "whole.part": "Part {n}/{total}, {span}",
    "whole.one": "{cameras}, {span}",
    "linked.around": "about {span}",
    "linked.this_event": "this event",
    "linked.same_person": "the same person by face",
    "linked.person_no_face": "a person in view, no face to compare",
    "linked.nothing": "{names}: no clip at that time (the camera slept, nothing moved or "
    "someone stood still)",
    "linked.from_archive": "from the archive",
    "linked.archive_failed": "the archive could not be read ({what}): clips no longer here are "
    "missing",
    # the incident across cameras (ADR-0022, ADR-0023): `time` never says "the same person"
    "incident.face": "🔗 The same person (by face): {camera}, {time}",
    "incident.look": "🔗 Probably the same person (clothes, model check): {camera}, {time}",
    "incident.time": "🔗 Someone was there around then: {camera}, {time}",
    "incident.missed": " (the judge had let it pass)",
    "incident.approx": "about {time}",
    "incident.digest": "🔗 With it: {parts}",
    "event.deleted": "The event is already deleted.",
    "event.deleted_short": "The event is deleted",
    # the digest
    "months": "January|February|March|April|May|June|July|August|September|October|"
    "November|December",
    "digest.evening": "🌙 <b>The day, {month} {day}</b>",
    "digest.so_far": "📋 <b>Today until {time}</b>",
    "digest.false_n": "not useful {n}",
    "digest.right_n": "useful {n}",
    "digest.unanswered_n": "unanswered {n}",
    "digest.by_marks": " By your marks: {list}.",
    "digest.alerts": "Alerts: {n}.{marks}",
    "digest.no_alerts": "No alerts.",
    "digest.common_false": "Not useful most often: {list}.",
    "digest.waiting_line": "{waiting} for an answer, the last at {time} ({camera}). The "
    "buttons are under the alert.",
    "digest.look": "No alert, but worth a look:",
    "digest.and_more": "…and {n} more",
    "digest.total": "All day: {clips}",
    "digest.unjudged": "Not checked by the judge: {n} ({why}).",
    "digest.deep": "Second look: {clips}; {disputed} to labelling (/label).",
    "digest.second_look": " (second look)",
    "digest.calibrated": " · in the digest by your marks",
    "n.days": "day|days",
    "n.clips": "clip|clips",
    "n.events": "event|events",
    "n.pauses": "pause|pauses",
    "n.waiting": "alert waits|alerts wait",
    "n.disputed": "disputed clip went|disputed clips went",
    "n.times": "time|times",
    "n.alerts": "alert|alerts",
    "n.strangers": "stranger|strangers",
    "unjudged.queue": "the queue did not reach it",
    "unjudged.none": "no verdict",
    "unjudged.context": "the frames do not fit the judge's model",
    "unjudged.timeout": "the judge ran out of time",
    "unjudged.network": "the judge is unreachable",
    "unjudged.budget": "the judge's budget is spent",
    "unjudged.auth": "the judge refused the key",
    "unjudged.rate_limited": "the judge is busy",
    "unjudged.server": "the judge failed",
    "unjudged.not_found": "the model was not found",
    "unjudged.bad_answer": "the judge's answer made no sense",
    "unjudged.unsure": "the judge is not sure",
    "unjudged.off": "the paid model is switched off",
    "unjudged.no_frames": "no frames",
    # commands
    "cmd.status": "cameras, today's events, the digest",
    "cmd.live": "live video (coming in the Vidette app)",
    "cmd.quiet": "quiet for an hour; /quiet off to end it",
    "cmd.test": "🧪 test: 15 min when our own people wake you like strangers",
    "cmd.help": "what the bot can do",
    "cmd.tuning": "what your 👍/👎 changed, and undo",
    "cmd.label": "label clips one by one",
    "cmd.vacation": "away: keep everything; /vacation off to end it",
    "cmd.chat": "who answers questions: Claude or the local model",
    # calibration (vidette.calibration, ADR-0020)
    "cal.what": "{scenario} ({camera})",
    "cal.why_one": "{times} 👎 “{reason}”",
    "cal.why_mixed": "{times} 👎 ({reasons})",
    "cal.no_reason": "no reason",
    "cal.bar": "🎚 {what} now wakes you only when the judge is {bar} % sure or more: {why}.",
    "cal.digest": "🎚 {what} is now in the digest only: {why}.",
    "cal.restored": "🎚 {what} wakes you again as the policy says: you marked 👍 one it had "
    "kept in the digest.",
    "cal.undone": "↩️ Taken back: {what} now wakes you {how}.",
    "cal.how.written": "as the policy says",
    "cal.how.bar": "only from {bar} % sure",
    "cal.how.digest": "only in the digest",
    "cal.list_title": "🎚 <b>What your 👍/👎 changed</b>",
    "cal.list_item": "{n}. {what}: {how} since {since} ({why})",
    "cal.list_hint": "A numbered button takes that change back. Critical alerts never go to "
    "the digest.",
    "cal.list_empty": "🎚 Your 👍/👎 have not changed anything yet. After {marks} 👎 and no 👍 "
    "on one kind of alert from one camera, it wakes you less often; critical alerts never go "
    "to the digest.",
    "cal.off": "🎚 Calibration from 👍/👎 is off (calibration.enabled: false).",
    "status.judge": "Judge: {judge}. Today {judged} with a verdict, {unjudged} without",
    "status.by_camera": "<b>Today by camera</b>",
    "status.last": ", last {time}",
    "status.alerts": ", alerts {n}",
    "status.not_kept": " · ⚠️ {count} not kept in 24 h (collector log)",
    "status.not_recording": " · ⚠️ not recording since {time} (disk)",
    "status.last_alert": "Last alert: {what}",
    "status.no_alert": "none",
    "status.quiet": "🔕 Quiet until {time}",
    "status.test_mode": "🧪 Test mode until {time}",
    # storage: the archive and vacation (vidette.archive, ADR-0035)
    "storage.vacation": "🏖 On vacation since {since}: nothing is deleted, the archive copies "
    "every hour. To end it: /vacation off",
    "storage.archive": "🗄 Archive: last copy {when}, {clips}, {size}{left}",
    "storage.left": "; {n} wait for the next night",
    "storage.there": "There: {days} day(s), {size}, {free} free",
    "storage.running": "🗄 Archive: copying since {since}",
    "storage.never": "🗄 Archive: the first copy comes in the night window {window}",
    "storage.problem": "⚠️ Archive: {what}",
    "storage.early": " (early: {cameras})",
    "storage.freed": ", {size} freed here",
    "archive.fetching": "📦 Getting the clip from the archive…",
    "archive.fetching_many": "📦 Some of these clips are only in the archive now: getting them…",
    "archive.unreachable": "🗄 The clip is no longer here and could not be read back from the "
    "archive ({what}). The archive's machine has to be on and online; try again later.",
    "storage.failing": "⚠️ Archive: clips are not being copied ({what}). They wait here, but a "
    "full camera folder still deletes its oldest clips nobody needs, without a copy. I say "
    "this once a day; /status has the rest.",
    "vacation.on": "🏖 Vacation is on: nothing is deleted, here or in the archive, and the "
    "archive copies every hour. Turn it off when you are back.",
    "vacation.off": "Vacation is off: the usual retention applies again.",
    "vacation.state_on": "🏖 On vacation since {since}: nothing is deleted.",
    "vacation.state_off": "Not on vacation. On vacation nothing is deleted, here or in the "
    "archive, until you turn it off.",
    "kb.vacation_on": "🏖 Turn vacation on",
    "kb.vacation_off": "Turn vacation off",
    "toast.vacation_on": "Vacation on",
    "toast.vacation_off": "Vacation off",
    "live": "📹 Live video will be right in the Vidette app, no other software. Until then: "
    "the latest events and the digest with /status.",
    "quiet.off": "🔔 Quiet is off: alerts arrive as usual.",
    "quiet.on": "🔕 Quiet until {time}. Critical alerts still come, the rest waits for the "
    "digest. To end it: /quiet off",
    "help": "I send alerts from the cameras and, in the evening, a summary of the day when "
    "there is something to look at.\n"
    "/status: cameras, today's events, the last alert and the digest\n"
    "/live: live video (coming in the Vidette app)\n"
    "/quiet: quiet for an hour (critical alerts still come), /quiet off: end it\n"
    "/test: 15 minutes when our own people wake you like strangers, to try the alerts "
    "(/test 60: an hour, /test stop: end it)\n"
    "/tuning: what your 👍/👎 changed, and undo\n"
    "/label: label clips one by one (a short video, the model's guess, a few buttons)\n"
    "/vacation: away, keep everything; /vacation off: back\n"
    "/chat: who answers questions, Claude or the local model\n"
    "Under an alert: 👍 right, 👎 false alarm (I'll ask why), Who is it?, Not sure, "
    "📹 Other cameras. Tap an answer to take it back.\n"
    "You can just ask: “where else was this person?” or “send the other cameras” in reply "
    "to an alert, “what happened at the gate after 9?”, “digest”.",
    "judge.off": "off (backend: none)",
    "judge.line": "{backend} {model}; since start {judged}, old ones skipped {skipped}",
    "judge.error": "; error: {error}",
    "judge.triage": (
        "; pre-filter: {now} first in line, {later} only when idle ({expired} waited too "
        "long), {skip} not judged"
    ),
    "judge.cloud": "; clips with people: cloud {model}, today {calls} calls, {usd}",
    "judge.cloud_usd_unknown": "cost unknown (no prices)",
    "judge.cloud_fallbacks": "; {n}× judged locally instead ({why})",
    # the paid model's daily cap (ADR-0028)
    "judge.paid_off": "; the paid model is switched off since {time}",
    "judge.paid_asked": "; the paid model is over ${cap} today (${usd}): asked, no answer yet",
    "judge.paid_go": "; the paid model is over ${cap} today (${usd}): kept on, stops at ${hard}",
    "cloud.over_cap": "💸 The paid model ({model}) has spent ${usd} today, more than your ${cap} "
    "a day. It keeps judging; at ${hard} it stops by itself until midnight. Keep it on?",
    "cloud.went_on": "✅ The paid model stays on. No more questions today.",
    "cloud.off_done": "⏸ The paid model is off: the local model judges every clip until you "
    "switch it back on.",
    "cloud.on_done": "▶️ The paid model is on again.",
    "cloud.is_off": "⏸ The paid model has been off since {time}: the local model judges every "
    "clip.",
    "kb.cloud_go": "Keep going",
    "kb.cloud_off": "Switch the paid model off",
    "kb.cloud_on": "Switch it back on",
    "toast.cloud_go": "Keeping it on",
    "toast.cloud_off": "Paid model off",
    "toast.cloud_on": "Paid model on",
    # test mode (vidette.testmode): the household counts as strangers for a while
    "testmode.on": "🧪 Test mode until {time}: our own people wake you like strangers, on "
    "every camera. These alerts come marked and stay out of the numbers. It ends by itself.",
    "testmode.stopped": "🧪 Test mode is off, back to normal.",
    "testmode.ended": "🧪 Test mode is over, back to normal.",
    "testmode.not_on": "🧪 Test mode is not on.",
    "testmode.usage": "🧪 /test: 15 minutes when our own people wake you like strangers; "
    "/test 60: an hour; /test stop: end it.",
    "kb.test_15": "🧪 15 min",
    "kb.test_60": "🧪 60 min",
    "kb.test_stop": "⏹ Stop",
    "toast.test_on": "Test mode until {time}",
    "toast.test_off": "Test mode off",
    "judge.compare": "; clips with people: both judge, {decides}",
    "judge.decides.either": "an alert from either goes out",
    "judge.decides.cloud": "the cloud decides",
    "judge.decides.local": "the local model decides",
    "judge.second": "; local opinions: {given} given, {waiting} waiting, {missed} never came",
    # two judges (ADR-0027): one line on the alert, a few in /status
    "opinion.pair": "{cloud}: {cloud_says} · local: {local_says}",
    "opinion.agree": "{cloud} and local: {what}",
    "opinion.cloud": "cloud",
    "opinion.thinking": "still thinking",
    "opinion.no_answer": "no answer",
    "opinion.unsure": "can't tell",
    "judges.title": "⚖️ <b>Two judges</b>",
    "judges.day": "last 24 h",
    "judges.week": "last 7 days",
    "judges.window": (
        "{period}: {compared} clips compared, agreed on {agree}; an alert only from "
        "{cloud} {only_cloud}, only from the local model {only_local}"
    ),
    "judges.unpaired": "; no second opinion {n}",
    "judges.empty": "{period}: no clip with both opinions yet",
    "judges.ratings": (
        "Your marks ({rated}, 7 days): {cloud} right {cloud_right}, local {local_right}"
    ),
    # taps and replies
    "toast.gone": "This alert is no longer available",
    "toast.who": "Who is it?",
    "toast.reply_what": "Reply to the bot's message: what was it",
    "toast.face_who": "Face {n}: who is it?",
    "toast.reply_name": "Reply to the bot's message with a name",
    "toast.collecting": "Collecting video from the other cameras…",
    "toast.whole_clip": "Sending the whole clip…",
    "toast.marked": "Marked: {what}",
    "toast.answer_undone": "Answer taken back",
    "toast.face_gone": "The event or the face is no longer available",
    "toast.person_gone": "The event, the face or the person is no longer available",
    "toast.failed": "Did not work: {error}",
    "toast.cal_undone": "Taken back",
    "toast.cal_gone": "Already taken back",
    "toast.decision_undone": "Decision taken back",
    "toast.no_alert_here": "this chat got no alert for this event; mark it in the web app",
    "prompt.what": "What was it? Reply to this message briefly.",
    "prompt.what_hint": "For example: the neighbours parking",
    "prompt.name": "What should I call {who} (face {face})? Reply to this message with a word "
    "or a phrase; “-” for no name.",
    "prompt.who_familiar": "this familiar person",
    "prompt.who_identity": "this identity",
    "prompt.hint_familiar": "Neighbour",
    "prompt.hint_name": "Name",
    "done": "Done: {what}",
    "ask.wait": "⏳ Looking at the recordings, the local model answers within a couple of minutes…",
    "ask.wait_cloud": "⏳ Looking at the recordings…",
    # who answers questions (/chat, ADR-0044)
    "chat.off": "Free questions are off in the config (assistant.backend: none).",
    "chat.state_cloud": "💬 Questions are answered by {name} ({model}). The question and "
    "what the tools find in the recordings go to {vendor}; no names, faces or frames.",
    "chat.state_cloud_names": "💬 Questions are answered by {name} ({model}). The question "
    "and what the tools find in the recordings go to {vendor}, with the names of our own "
    "people (share_identities); no faces or frames.",
    "chat.falls_back": " When it cannot answer, the local model does.",
    "chat.state_local": "💬 Questions are answered by the local model ({model}): nothing "
    "leaves the house, an answer takes up to a couple of minutes.",
    "chat.cloud_unavailable": "Right now {name} is not asked ({why}): the local model answers.",
    "chat.why.off": "the paid model is switched off",
    "chat.why.budget": "today's limit of spend or calls is reached",
    "chat.why.auth": "no API key",
    "chat.why.unavailable": "its SDK is not installed",
    "chat.no_cloud": "No cloud model is configured (understanding.vlm.cloud), so there is "
    "nothing to switch to.",
    "chat.now_cloud": "Done: {name} answers now.",
    "chat.now_local": "Done: the local model answers now.",
    "kb.chat_local": "Local",
    "kb.chat_current": "✓ {name}",
    # the assistant
    "assistant.can_do": "I can: send video from every camera at the moment of an alert "
    "(“send the other cameras” in reply to an alert), find where else a person was seen by "
    "face (“where else was this person?”), find events (“what happened on the street after "
    "12:00?”, “today's alerts”), tell the details of an event and the day's digest, mark an "
    "alert right or false.",
    "assistant.off": "Free questions are off (assistant.backend: none). ",
    "assistant.model_failed": "The model did not answer ({error}). Try later. ",
    "assistant.all_cameras": "All cameras at that moment, in one video:",
    "assistant.time_approx": " (approximate time)",
    "assistant.no_video": "No video: only this camera recorded at that moment.",
    "assistant.face_ours_or_small": "The face here was recognized as one of us or is too "
    "small: nothing to compare.",
    "assistant.no_face": "No face was found in this event, so the person cannot be compared "
    "with other recordings. I do not compare people by clothing or height. I can send what "
    "the other cameras recorded at that moment.",
    "assistant.number": "#{id}",
    "assistant.first_seen": "{head}: no other sightings this week, this is the first.",
    "assistant.seen": "{head}: {total} in {days} in all; other sightings: {listed}{tail}.",
    "assistant.and_more": " and {n} more",
    "assistant.no_answer": "Found nothing to answer. ",
    "assistant.marked_test": "Marked: right, a test by one of us; it does not count as a "
    "false alarm.",
    "assistant.incident_head": "Other cameras around this alert:",
    "assistant.incident_none": "No other camera saw a person within a few minutes of it.",
    "assistant.too_slow": "Did not manage to answer. ",
    "assistant.err.limit": "the daily limit of questions is spent",
    "assistant.err.timeout": "it ran out of time",
    "assistant.err.unreachable": "it is unreachable: {name}",
    "assistant.err.context": "the question and what was found did not fit the model",
    "assistant.err.unclear": "its answer made no sense",
    "tool.bad_time": "did not understand the time “{text}”: use HH:MM, YYYY-MM-DD HH:MM or -2h",
    "tool.unknown": "there is no tool {name}",
    "tool.no_event": "no event given: reply to an alert or give its id",
    "tool.event_missing": "there is no event {id}",
    "tool.identities_off": "identities by face are off (people.track_unknown)",
    "tool.identity_number": "an identity number is needed, for example 12",
    "tool.identity_missing": "there is no identity #{n}",
    "tool.unknown_camera": "there is no camera “{name}”; the cameras: {cameras}",
    "tool.whole_nobody": "around {time} no camera saw a person",
    "tool.no_clip": "{cameras}: no clip for {span}. A camera records on motion, and a "
    "person standing still does not start a recording: someone may have been there "
    "unrecorded. Nearest clips: {nearest}.",
    "tool.nearest": "{camera} before {before}, after {after}",
    "tool.nearest_none": "none within two hours",
    "original.caption": "{camera}, {span}, as the camera recorded it",
    "original.fitted": "{camera}, {span}, {height}p: made smaller to fit Telegram's 50 MB",
    "tool.mark_chat_only": "marking works only from the chat with the bot",
    "tool.answer_values": "answer: right, wrong or unsure",
    "tool.digest_chat_only": "the digest is only available in the chat with the bot",
    # labelling clips one by one: /label (vidette.telegram.review)
    "review.head": "🏷 {i} of {n} · {camera} · {when}",
    "review.weak": " · weak camera",
    "review.guess": "Looks like: {what}. {line}",
    "review.guess_bare": "Looks like: {what}.",
    "review.unsure": "The model is not sure. {line}",
    "review.no_guess": "No guess: what is it?",
    "review.answered": "✓ {what}",
    "review.kb.ok": "ok",
    "review.kb.alert": "alert",
    "review.kb.courier": "courier",
    "review.kb.ours": "ours",
    "review.kb.animal": "animal",
    "review.kb.other": "other",
    "review.kb.back": "← back",
    "review.kb.fix": "↩️ correct",
    "review.kb.go": "Show {n}",
    "review.which": "Which one?",
    "review.no_guess_toast": "There is no guess: pick an answer",
    "review.no_alerts": "No scenario alerts here: pick another answer",
    "review.already": "Already marked: {what}",
    "review.gone": "This clip is gone",
    "review.failed": "The answer was not saved",
    "review.saved": "Saved: {what}",
    "review.fixed": "Corrected: {what}",
    "review.fix_pick": "Pick the right answer",
    "review.fix_late": "Answered over {hours} h ago: correct it with vidette label apply",
    "review.write": "Write in a few words",
    "review.prompt": "What is it? A few words, for example “a neighbour”, “a cat on the "
    "fence”, “don't know”.",
    "review.prompt_hint": "a few words",
    "review.empty": "🏷 Nothing to label: no drafts are waiting.",
    "review.done_all": "🏷 Done, everything is labelled. Thank you!",
    "review.done_more": "🏷 Done, thank you! {count} still wait: /label",
    "review.off": "Labelling in the bot is off (notifications.telegram.review).",
    "review.not_here": "Labelling goes to another chat of this bot.",
    "review.offer": "🏷 {count} wait to be labelled. Look at {n}?",
    "review.starting": "Here they come",
    "review.s.unlabelled": "don't know",
    "review.s.other": "other",
    "review.s.passer_by": "passer-by",
    "review.s.courier_at_door": "courier",
    "review.s.visitor_at_door": "visitor",
    "review.s.door_handle_attempt": "tries the door",
    "review.s.lingering_at_door": "lingers at the door",
    "review.s.household_member": "ours",
    "review.s.cat": "cat",
    "review.s.dog": "dog",
    "review.s.animal": "animal",
    "review.s.car_passing": "car passing",
    "review.s.car_lights": "headlights",
    "review.s.night_noise": "night noise",
    # --- usefulness and what it teaches (ADR-0033) ---
    "kb.useful": "👍 useful",
    "kb.not_useful": "👎 not useful",
    "kb.fix": "↩️ correct",
    "answer.useful": "useful",
    "answer.not_useful": "not useful",
    "answer.not_useful_why": "not useful, {why}",
    "toast.why_not_useful": "Why not useful? One tap",
    "toast.fix": "Choose again",
    "reason.error.button": "The description is wrong",
    "reason.error.short": "wrong description",
    "reason.none.short": "no reason",
    "why.lowered": "Without the test this would have gone to the digest: it looks like the "
    "alerts you marked not needed.",
    "why.rule": "Without the test this would have gone to the digest: a digest-only rule.",
    "digest.lowered": " · in the digest: like the ones you did not need",
    "digest.ruled": " · in the digest by your rule",
    "why.household": "Without the test this would have gone to the digest: only our own "
    "people, recognised for sure.",
    "digest.household": " (no alarm needed)",
    "status.useful_head": "<b>Useful</b>, of the rated alerts: 24 h · 7 d",
    "status.useful_total": "All: {day} · {week}{inferred}",
    "status.useful_inferred": " ({n} from the old 👍/👎)",
    "status.useful_by": "{what}: {list}",
    "status.useful_cameras": "By camera",
    "status.useful_scenarios": "By scenario",
    "status.useful_times": "By time of day",
    "status.lowered": "To the digest by your marks or rules, 24 h: {n}",
    "time.night": "night",
    "time.morning": "morning",
    "time.afternoon": "afternoon",
    "time.evening": "evening",
    "suggest.text": "💡 <b>A suggestion</b>\n{camera}, {when}: «{scenario}». Rated {rated} in "
    "{days} days, none useful ({reasons}).\nApply, and such alerts {when} on this camera go "
    "to the evening digest instead of waking anyone. Critical ones and someone not "
    "recognised at night still wake.",
    "suggest.day": "by day {hours}",
    "suggest.night": "at night {hours}",
    "suggest.applied": "✅ Applied: «{scenario}» {when} on {camera} now goes to the digest. "
    "The settings were copied before the change.",
    "suggest.declined": "Nothing changed. I will ask again only if twice as many marks say "
    "the same.",
    "suggest.failed": "The settings were not changed: {error}",
    "suggest.undone": "↩️ Undone: «{scenario}» {when} on {camera} wakes as before.",
    "suggest.gone": "This suggestion is no longer open",
    "kb.apply": "✅ Apply",
    "kb.not_needed": "Not needed",
}

RU: dict[str, str] = {
    "answer.right": "верно",
    "answer.wrong": "ложная",
    "answer.unsure": "не знаю",
    "answer.ours": "свой",
    "answer.marked": "отмечено",
    "kb.right": "👍 верно",
    "kb.wrong": "👎 ложная",
    "kb.unsure_done": "🤷 не знаю",
    "kb.who": "Кто это?",
    "kb.no_reason": "Без причины",
    "kb.face": "Лицо {n}: {word}",
    "kb.back": "← Назад",
    "kb.ours": "Свой: {name}",
    "kb.familiar": "Знакомый: {name}",
    "kb.new_familiar": "Новый знакомый…",
    "kb.new_identity": "Новая личность…",
    "kb.stranger": "Чужой",
    "kb.undo_face": "Отменить решение",
    "kb.other_cameras": "📹 Другие камеры",
    "kb.whole_clip": "🎞 Весь ролик · {span}",
    "kb.cal_undo": "↩️ Отменить",
    "kb.cal_undo_n": "↩️ {n}",
    "face.small": "мелкое",
    "face.unknown": "незнакомое",
    "reason.passing.button": "Прохожие",
    "reason.passing.short": "прохожие",
    "reason.car_use.button": "Сел в машину, своя",
    "reason.car_use.short": "своя машина",
    "reason.ours.button": "Свои",
    "reason.ours.short": "свои",
    "reason.animal.button": "Животное",
    "reason.animal.short": "животное",
    "reason.vehicle.button": "Проехала машина",
    "reason.vehicle.short": "машина",
    "reason.light.button": "Свет, тень, дождь",
    "reason.light.short": "свет, тень",
    "reason.stalled.button": "Запись зависла",
    "reason.stalled.short": "запись зависла",
    "reason.camera.button": "Не та камера",
    "reason.camera.short": "не та камера",
    "reason.unimportant.button": "Верно, но не нужно",
    "reason.unimportant.short": "не нужно",
    "reason.other.button": "Другое: напишу",
    "reason.other.short": "другое",
    "who.small_face": "лицо мелкое",
    "who.stranger": "незнакомец",
    "who.named": "{name} (№{id})",
    "who.suspicious": "⚠️ подозрительный №{id}",
    "who.stranger_n": "незнакомец №{id}",
    "who.small_suffix": " (лицо мелкое)",
    "who.small_suffix_many": " (лица мелкие)",
    "who.first_time": "впервые",
    "who.nth_today": "{nth} раз за сегодня",
    "who.nth_over_days": "{nth} раз за {days}",
    "who.cameras_hour": " ({cameras} за час)",
    "who.joined": "{who}, {count}",
    "who.no_people": "людей не видно",
    "who.unchecked": "лица не проверялись",
    "who.ours_named": "свой: {names}",
    "who.ours_named_many": "свои: {names}",
    "who.ours_one": "свой",
    "who.ours_many": "свои",
    "who.familiar_named": "знакомый: {names}",
    "who.familiar_one": "знакомый",
    "who.familiar_many": "знакомые",
    "who.and": " и ",
    "who.no_face": "лицо не найдено",
    "who.raised": " · уровень поднят: приходит не первый раз",
    "alert.test": "🧪 <b>Проверка канала</b> (настоящий клип, настоящий судья)",
    "alert.test_mode": "🧪 Тестовый режим до {time}",
    "alert.title": "{icon} <b>Тревога: {level}</b>",
    "alert.not_alert": "🔔 <b>Событие, не тревога</b>",
    "alert.more_here": "Ещё на этой камере: {n}",
    "alert.upgrade": "⬆️ <b>Уровень выше: {level}</b>",
    "alert.no_description": "без описания",
    "alert.no_verdict": "Вердикта нет: {why}",
    "alert.judge_unsure": "Судья не уверен: {why}",
    "alert.presence": "Стоит на одном месте около {minutes} мин, с {since}",
    "alert.vehicle": "Наша машина: {name}",
    "alert.vehicle_stranger": "Наша машина: {name} · человек не узнан как свой",
    "alert.vehicle_household": "Наша машина: {name} · свои",
    "alert.label_failed": "Оценку сохранил, но в обучающий набор этот ролик не попал.",
    "alert.frames_failed": " Кадры не отправились.",
    "alert.late": "⏳ С опозданием: в {time} Telegram был недоступен.",
    "late.dropped_one": "⏳ Тревога в {time} не отправлена: Telegram слишком долго был "
    "недоступен. День целиком: /status.",
    "late.dropped_many": "⏳ {alerts} с {first} до {last} не отправлены: Telegram слишком "
    "долго был недоступен. День целиком: /status.",
    "note.early": "По первым секундам записи; весь ролик пришлю в это сообщение.",
    "note.clip_not_alert": "Уточнено по всему ролику: это не тревога.",
    "note.clip_unjudged": "Весь ролик судья не оценил; тревога по первым секундам.",
    "note.clip_refined": "Уточнено по всему ролику.",
    "video.too_big_whole": "🎞 Весь ролик {mb} МБ, больше лимита: ",
    "video.too_big": "🎞 Ролик {mb} МБ, больше лимита: ",
    "video.watch_home": "смотреть дома",
    "video.watch_app": "смотреть в Vidette",
    "video.whole_gone": "Весь ролик уже не хранится.",
    "why.no_verdict": "Без проверки это ушло бы в сводку: судья не вынес вердикт.",
    "why.not_alert": "Без проверки это ушло бы в сводку: судья не считает это тревогой.",
    "why.quiet": "Без проверки это ушло бы в сводку: включена тишина.",
    "why.known": "Без проверки это ушло бы в сводку: узнаны только свои.",
    "why.plain": "Без проверки это ушло бы в сводку.",
    "why.calibrated": "Без проверки это ушло бы в сводку: так настроили ваши 👍/👎 (/tuning).",
    "level.by_policy": "по политике",
    "level.none": "нет",
    "scenario.quiet": "тихо",
    "scenario.other": "другое",
    "mark.done": "✅ Отмечено: {word}",
    "mark.ours_person": "свой ({name})",
    "face.undone": "↩️ Решение по лицу отменено",
    "face.number": " (№{id})",
    "face.stranger": "чужой{number}",
    "face.unsure": "не знаю",
    "face.familiar_named": "знакомый «{name}»{number}",
    "face.familiar": "знакомый{number}",
    "face.suspicious": "подозрительный{number}",
    "face.identity": "личность №{id}",
    "face.identity_named": " «{name}»",
    "face.ours": "свой",
    "face.ours_named": "свой: {name}",
    "span.seconds": "{n} с",
    "latency.title": "⏱ <b>Где ушло время</b>",
    "latency.from_person": "От человека в кадре до тревоги: {span}",
    "latency.from_frame": "От первого кадра до тревоги: {span}",
    "stage.requested": "камера проснулась",
    "stage.motion": "движение",
    "stage.first_frame": "первый кадр",
    "stage.person_seen": "человек в кадре",
    "stage.early": "первые секунды записаны",
    "stage.early_picked_up": "сервер взял их",
    "stage.early_judge_started": "судья начал",
    "stage.early_judge_finished": "судья ответил",
    "stage.closed": "ролик готов",
    "stage.picked_up": "сервер взял ролик",
    "stage.judge_started": "судья начал",
    "stage.judge_finished": "судья ответил",
    "stage.sent": "тревога ушла",
    "stream.interrupted": "Запись прерывалась",
    "stream.up_to": "до {n} с",
    "place.left": "слева",
    "place.right": "справа",
    "place.top": "сверху",
    "place.bottom": "снизу",
    "place.centre": "по центру",
    "mosaic.title": "📹 <b>Все камеры, {start}–{end}</b>",
    "mosaic.place": "{place}: {name}",
    "mosaic.approximate": "{names}: время примерное, эта камера отдаёт запись с задержкой, "
    "её картинка может отставать от остальных",
    "mosaic.none": "📹 Около {time} другие камеры ничего не записали.",
    "mosaic.failed": "Склеить видео не получилось.",
    "mosaic.part": "Часть {n} из {total}",
    "kb.alarm_on": "🚨 Включить тревогу",
    "kb.alarm_off": "⏹ Выключить тревогу",
    "kb.alarm_yes": "✅ Да, включить",
    "kb.alarm_cancel": "Отмена",
    "status.alarm_on": "🚨 Тревога включена с {time} ({who})",
    "status.alarm_off": "🔇 Тревога выключена (сирена и свет: {cameras})",
    "alarm.someone": "кто-то",
    "alarm.camera_failed": "⚠️ {camera}: {why}",
    "alarm.nothing_worked": "Ни одна камера не включилась.",
    "alarm.on": "🚨 <b>Тревога включена</b>: {who}, {time}. Сирена и свет на камерах {cameras}, "
    "пока кто-нибудь не выключит.",
    "alarm.off": "✅ <b>Тревога выключена</b>: {who}, {time}. Была включена {minutes} мин.",
    "alarm.confirm": "🚨 Включить сирену и свет на камерах {cameras}? Они будут работать, пока "
    "кто-нибудь не выключит.",
    "alarm.cancelled": "Тревога не включена.",
    "alarm.toast_confirm": "Подтвердите в сообщении ниже",
    "alarm.toast_on": "Тревога включена",
    "alarm.toast_failed": "Камеры не ответили, тревога не включилась",
    "alarm.toast_already_on": "Тревога уже включена",
    "alarm.toast_already_off": "Тревога уже выключена",
    "alarm.toast_off": "Тревога выключена",
    "alarm.remind": "🚨 Тревога всё ещё включена: с {time} ({who}), {minutes} мин.",
    "alarm.restarted": "🚨 Тревога включена с {time} ({who}). Vidette перезапускался, камерам "
    "команда отправлена снова.",
    "alarm.why_unreachable": "камера не отвечает",
    "alarm.why_login": "камера не пустила (логин)",
    "alarm.why_unsupported": "камера этого не умеет",
    "alarm.why_refused": "камера отказала",
    "whole.caption": "📹 {cameras}, {span}: всё время, пока человек был в кадре, без "
    "перерывов дольше минуты",
    "whole.cut": "только {minutes} мин, вокруг тревоги",
    "whole.skipped": "пропущено {spans}: записи нет (камера пишет по движению, а "
    "неподвижно стоящий человек запись не запускает)",
    "whole.skipped_all": "пропущено {spans}: записи нет ни у одной камеры (они пишут по "
    "движению, а неподвижно стоящий человек запись не запускает)",
    "whole.silent": "без звука: эти записи сделаны без него",
    "whole.part": "Часть {n}/{total}, {span}",
    "whole.one": "{cameras}, {span}",
    "linked.around": "около {span}",
    "linked.this_event": "это событие",
    "linked.same_person": "тот же человек по лицу",
    "linked.person_no_face": "человек в кадре, но лицо не сравнить",
    "linked.nothing": "{names}: в это время записи нет (камера спала, движения не было или "
    "человек стоял неподвижно)",
    "linked.from_archive": "из архива",
    "linked.archive_failed": "архив не прочитать ({what}): роликов, которых здесь уже нет, "
    "не будет",
    # происшествие на нескольких камерах (ADR-0022, ADR-0023): `time` не «тот же человек»
    "incident.face": "🔗 Тот же человек (по лицу): {camera}, {time}",
    "incident.look": "🔗 Похоже, тот же человек (одежда, сверено моделью): {camera}, {time}",
    "incident.time": "🔗 Примерно тогда же кто-то был: {camera}, {time}",
    "incident.missed": " (судья это пропустил)",
    "incident.approx": "около {time}",
    "incident.digest": "🔗 Вместе с ним: {parts}",
    "event.deleted": "Событие уже удалено.",
    "event.deleted_short": "Событие удалено",
    "months": "января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря",
    "digest.evening": "🌙 <b>Итог дня, {day} {month}</b>",
    "digest.so_far": "📋 <b>Сегодня к {time}</b>",
    "digest.false_n": "не полезных {n}",
    "digest.right_n": "полезных {n}",
    "digest.unanswered_n": "без ответа {n}",
    "digest.by_marks": " По вашим отметкам: {list}.",
    "digest.alerts": "Тревог: {n}.{marks}",
    "digest.no_alerts": "Тревог не было.",
    "digest.common_false": "Не полезны чаще всего: {list}.",
    "digest.waiting_line": "{waiting} ответа, последняя в {time} ({camera}). Кнопки под тревогой.",
    "digest.look": "Без тревоги, но стоит взглянуть:",
    "digest.and_more": "…и ещё {n}",
    "digest.total": "Всего за день {clips}",
    "digest.unjudged": "Не проверено судьёй: {n} ({why}).",
    "digest.deep": "Перепроверка: {clips}; {disputed} на разметку (/label).",
    "digest.second_look": " (перепроверка)",
    "digest.calibrated": " · в сводке по вашим отметкам",
    "n.days": "день|дня|дней",
    "n.clips": "ролик|ролика|роликов",
    "n.events": "событие|события|событий",
    "n.pauses": "пауза|паузы|пауз",
    "n.waiting": "тревога ждёт|тревоги ждут|тревог ждут",
    "n.disputed": "спорный ушёл|спорных ушли|спорных ушли",
    "n.times": "раз|раза|раз",
    "n.alerts": "тревога|тревоги|тревог",
    "n.strangers": "незнакомец|незнакомца|незнакомцев",
    "unjudged.queue": "не дошла очередь",
    "unjudged.none": "нет вердикта",
    "unjudged.context": "кадры не помещаются в модель судьи",
    "unjudged.timeout": "судья не успел",
    "unjudged.network": "судья недоступен",
    "unjudged.budget": "бюджет судьи исчерпан",
    "unjudged.auth": "судья не принял ключ",
    "unjudged.rate_limited": "судья занят",
    "unjudged.server": "ошибка судьи",
    "unjudged.not_found": "модель не найдена",
    "unjudged.bad_answer": "непонятный ответ судьи",
    "unjudged.unsure": "судья не уверен",
    "unjudged.off": "платная модель выключена",
    "unjudged.no_frames": "нет кадров",
    "cmd.status": "камеры, события за сегодня, сводка",
    "cmd.live": "живое видео (будет в приложении Vidette)",
    "cmd.quiet": "тишина на час; /quiet off снять",
    "cmd.test": "🧪 тест: 15 минут свои будят, как чужие",
    "cmd.help": "что умеет бот",
    "cmd.tuning": "что изменили ваши 👍/👎, и отмена",
    "cmd.label": "разметка клипов по одному",
    "cmd.vacation": "отпуск: хранить всё; выключить: /vacation off",
    "cmd.chat": "кто отвечает на вопросы: Claude или локальная модель",
    "cal.what": "{scenario} ({camera})",
    "cal.why_one": "{times} 👎 «{reason}»",
    "cal.why_mixed": "{times} 👎 ({reasons})",
    "cal.no_reason": "без причины",
    "cal.bar": "🎚 {what} теперь будит, только если судья уверен на {bar} % и больше: {why}.",
    "cal.digest": "🎚 {what} теперь только в сводке: {why}.",
    "cal.restored": "🎚 {what} снова будит, как в правилах: вы отметили 👍 то, что было "
    "только в сводке.",
    "cal.undone": "↩️ Отменено: {what} теперь будит {how}.",
    "cal.how.written": "как в правилах",
    "cal.how.bar": "только от {bar} % уверенности",
    "cal.how.digest": "только в сводке",
    "cal.list_title": "🎚 <b>Что изменили ваши 👍/👎</b>",
    "cal.list_item": "{n}. {what}: {how} с {since} ({why})",
    "cal.list_hint": "Кнопка с номером отменяет изменение. Критичное никогда не уходит в сводку.",
    "cal.list_empty": "🎚 Ваши 👍/👎 пока ничего не изменили. После {marks} 👎 без единого 👍 "
    "на одном виде тревог одной камеры он будит реже; критичное никогда не уходит в сводку.",
    "cal.off": "🎚 Настройка по 👍/👎 выключена (calibration.enabled: false).",
    "status.judge": "Судья: {judge}. Сегодня вердиктов {judged}, без вердикта {unjudged}",
    "status.by_camera": "<b>Сегодня по камерам</b>",
    "status.last": ", последнее {time}",
    "status.alerts": ", тревог {n}",
    "status.not_kept": " · ⚠️ не сохранено за 24 ч: {count} (лог коллектора)",
    "status.not_recording": " · ⚠️ не пишет с {time} (диск)",
    "status.last_alert": "Последняя тревога: {what}",
    "status.no_alert": "не было",
    "status.quiet": "🔕 Тишина до {time}",
    "status.test_mode": "🧪 Тестовый режим до {time}",
    # хранение: архив и отпуск (vidette.archive, ADR-0035)
    "storage.vacation": "🏖 Отпуск с {since}: ничего не удаляется, архив копирует каждый час. "
    "Выключить: /vacation off",
    "storage.archive": "🗄 Архив: последняя копия {when}, {clips}, {size}{left}",
    "storage.left": "; ещё {n} ждут следующей ночи",
    "storage.there": "Там: {days} дн., {size}, свободно {free}",
    "storage.running": "🗄 Архив: копирует с {since}",
    "storage.never": "🗄 Архив: первая копия будет ночью, {window}",
    "storage.problem": "⚠️ Архив: {what}",
    "storage.early": " (досрочно: {cameras})",
    "storage.freed": ", здесь освобождено {size}",
    "archive.fetching": "📦 Достаю ролик из архива…",
    "archive.fetching_many": "📦 Части роликов здесь уже нет, достаю их из архива…",
    "archive.unreachable": "🗄 Ролика здесь уже нет, а из архива его не достать ({what}). "
    "Компьютер с архивом должен быть включён и в сети; попробуйте позже.",
    "storage.failing": "⚠️ Архив: ролики не копируются ({what}). Пока они ждут здесь, но "
    "заполненная папка камеры всё равно удаляет старые ненужные ролики, уже без копии. "
    "Пишу об этом раз в день, подробности в /status.",
    "vacation.on": "🏖 Отпуск включён: ничего не удаляется ни здесь, ни в архиве, архив "
    "копирует каждый час. Выключите, когда вернётесь.",
    "vacation.off": "Отпуск выключен: снова обычные сроки хранения.",
    "vacation.state_on": "🏖 Отпуск с {since}: ничего не удаляется.",
    "vacation.state_off": "Отпуск выключен. В отпуске ничего не удаляется ни здесь, ни в "
    "архиве, пока вы его не выключите.",
    "kb.vacation_on": "🏖 Включить отпуск",
    "kb.vacation_off": "Выключить отпуск",
    "toast.vacation_on": "Отпуск включён",
    "toast.vacation_off": "Отпуск выключен",
    "live": "📹 Живое видео будет прямо в приложении Vidette, без отдельных программ. Пока его "
    "нет: последние события и сводка по команде /status.",
    "quiet.off": "🔔 Тишина выключена: тревоги приходят как обычно.",
    "quiet.on": "🔕 Тишина до {time}. Критичные тревоги всё равно придут, остальное копится "
    "в сводку. Снять: /quiet off",
    "help": "Я присылаю тревоги с камер и вечером итог дня, если есть что посмотреть.\n"
    "/status: камеры, события за сегодня, последняя тревога и сводка\n"
    "/live: живое видео (будет в приложении Vidette)\n"
    "/quiet: тишина на час (критичное всё равно придёт), /quiet off: снять\n"
    "/test (или /тест): 15 минут свои будят, как чужие, чтобы проверить тревоги "
    "(/тест 60: на час, /тест стоп: выключить)\n"
    "/tuning: что изменили ваши 👍/👎, и отмена\n"
    "/label (или /разметка): разметка клипов по одному: короткое видео, догадка модели, "
    "кнопки\n"
    "/vacation (или /отпуск): отпуск, хранить всё; /vacation off: вернулись\n"
    "/chat (или /чат): кто отвечает на вопросы, Claude или локальная модель\n"
    "Под тревогой: 👍 верно, 👎 ложная (спрошу почему), Кто это?, Не знаю, 📹 Другие камеры. "
    "Ответ можно отменить, нажав на него.\n"
    "Можно просто спросить: «где ещё был этот человек?» или «пришли другие камеры» в ответ "
    "на тревогу, «что было у калитки после 9?», «сводка».",
    "judge.off": "выключен (backend: none)",
    "judge.line": "{backend} {model}; с запуска {judged}, пропущено старых {skipped}",
    "judge.error": "; ошибка: {error}",
    "judge.triage": (
        "; предфильтр: {now} в первую очередь, {later} только в свободное время "
        "({expired} не дождались), {skip} не отправлены судье"
    ),
    "judge.cloud": "; клипы с людьми: облако {model}, сегодня {calls} запросов, {usd}",
    "judge.cloud_usd_unknown": "стоимость неизвестна (цены не заданы)",
    "judge.cloud_fallbacks": "; {n}× вместо облака судил локальный ({why})",
    "judge.paid_off": "; платная модель выключена с {time}",
    "judge.paid_asked": "; платная модель сегодня сверх ${cap} (${usd}): спросил, ответа нет",
    "judge.paid_go": "; платная модель сегодня сверх ${cap} (${usd}): продолжаем, стоп на ${hard}",
    "cloud.over_cap": "💸 Платная модель ({model}) потратила сегодня ${usd}, больше порога "
    "${cap} в день. Она продолжает проверять; на ${hard} остановится сама до полуночи. "
    "Продолжать?",
    "cloud.went_on": "✅ Платная модель работает дальше. Сегодня больше не спрошу.",
    "cloud.off_done": "⏸ Платная модель выключена: все ролики проверяет локальная, пока не "
    "включите снова.",
    "cloud.on_done": "▶️ Платная модель снова включена.",
    "cloud.is_off": "⏸ Платная модель выключена с {time}: все ролики проверяет локальная.",
    "kb.cloud_go": "Продолжать",
    "kb.cloud_off": "Выключить платную модель",
    "kb.cloud_on": "Включить снова",
    "toast.cloud_go": "Продолжаем",
    "toast.cloud_off": "Платная модель выключена",
    "toast.cloud_on": "Платная модель включена",
    "testmode.on": "🧪 Тестовый режим до {time}: свои будят, как чужие, на всех камерах. "
    "Такие тревоги приходят с пометкой и не попадают в статистику. Выключится сам.",
    "testmode.stopped": "🧪 Тестовый режим выключен, всё как обычно.",
    "testmode.ended": "🧪 Тестовый режим закончился, всё как обычно.",
    "testmode.not_on": "🧪 Тестовый режим и так выключен.",
    "testmode.usage": "🧪 /тест: 15 минут свои будят, как чужие; /тест 60: на час; "
    "/тест стоп: выключить.",
    "kb.test_15": "🧪 15 мин",
    "kb.test_60": "🧪 60 мин",
    "kb.test_stop": "⏹ Стоп",
    "toast.test_on": "Тест до {time}",
    "toast.test_off": "Тест выключен",
    "judge.compare": "; клипы с людьми: судят обе модели, {decides}",
    "judge.decides.either": "тревога, если её подняла любая",
    "judge.decides.cloud": "решает облако",
    "judge.decides.local": "решает локальная",
    "judge.second": "; мнений локальной: {given}, в очереди {waiting}, не успела {missed}",
    "opinion.pair": "{cloud}: {cloud_says} · локальная: {local_says}",
    "opinion.agree": "{cloud} и локальная: {what}",
    "opinion.cloud": "облако",
    "opinion.thinking": "ещё думает",
    "opinion.no_answer": "нет ответа",
    "opinion.unsure": "не ясно",
    "judges.title": "⚖️ <b>Два судьи</b>",
    "judges.day": "за сутки",
    "judges.week": "за 7 дней",
    "judges.window": (
        "{period}: сравнено {compared}, согласны в {agree}; тревога только у {cloud} "
        "{only_cloud}, только у локальной {only_local}"
    ),
    "judges.unpaired": "; без второго мнения {n}",
    "judges.empty": "{period}: пока нет роликов с мнением обеих",
    "judges.ratings": (
        "Ваши оценки ({rated}, 7 дней): {cloud} прав в {cloud_right}, локальная в "
        "{local_right}"
    ),
    "toast.gone": "Эта тревога уже недоступна",
    "toast.who": "Кто это?",
    "toast.reply_what": "Ответьте на сообщение бота: что это было",
    "toast.face_who": "Лицо {n}: кто это?",
    "toast.reply_name": "Ответьте именем на сообщение бота",
    "toast.collecting": "Собираю видео с других камер…",
    "toast.whole_clip": "Присылаю весь ролик…",
    "toast.marked": "Отмечено: {what}",
    "toast.answer_undone": "Ответ отменён",
    "toast.face_gone": "Событие или лицо уже недоступно",
    "toast.person_gone": "Событие, лицо или человек уже недоступны",
    "toast.failed": "Не вышло: {error}",
    "toast.cal_undone": "Отменено",
    "toast.cal_gone": "Уже отменено",
    "toast.decision_undone": "Решение отменено",
    "toast.no_alert_here": "по этому событию в этом чате не было тревоги; отметьте его в "
    "веб-приложении",
    "prompt.what": "Что это было? Ответьте на это сообщение коротко.",
    "prompt.what_hint": "Например: соседи паркуются",
    "prompt.name": "Как назвать {who} (лицо {face})? Ответьте на это сообщение одним словом "
    "или фразой; «-» без имени.",
    "prompt.who_familiar": "знакомого",
    "prompt.who_identity": "эту личность",
    "prompt.hint_familiar": "Соседка",
    "prompt.hint_name": "Имя",
    "done": "Готово: {what}",
    "ask.wait": "⏳ Смотрю записи, локальная модель отвечает до пары минут…",
    "ask.wait_cloud": "⏳ Смотрю записи…",
    "chat.off": "Свободные вопросы выключены в настройках (assistant.backend: none).",
    "chat.state_cloud": "💬 На вопросы отвечает {name} ({model}). Вопрос и то, что нашлось "
    "в записях, уходят в {vendor}; без имён, лиц и кадров.",
    "chat.state_cloud_names": "💬 На вопросы отвечает {name} ({model}). Вопрос и то, что "
    "нашлось в записях, уходят в {vendor}, с именами своих (share_identities); без лиц и "
    "кадров.",
    "chat.falls_back": " Если он не ответит, ответит локальная модель.",
    "chat.state_local": "💬 На вопросы отвечает локальная модель ({model}): ничего не уходит "
    "из дома, ответ до пары минут.",
    "chat.cloud_unavailable": "Сейчас {name} не спрашиваю ({why}): отвечает локальная модель.",
    "chat.why.off": "платная модель выключена",
    "chat.why.budget": "дневной лимит расходов или вызовов исчерпан",
    "chat.why.auth": "нет ключа API",
    "chat.why.unavailable": "не установлен её SDK",
    "chat.no_cloud": "Облачная модель не настроена (understanding.vlm.cloud), переключаться "
    "не на что.",
    "chat.now_cloud": "Готово: теперь отвечает {name}.",
    "chat.now_local": "Готово: теперь отвечает локальная модель.",
    "kb.chat_local": "Локальная",
    "kb.chat_current": "✓ {name}",
    "assistant.can_do": "Я умею: присылать видео со всех камер в момент тревоги («пришли "
    "другие камеры» в ответ на тревогу), искать, где ещё был человек по лицу («где ещё был "
    "этот человек?»), находить события («что было на улице после 12:00?», «тревоги за "
    "сегодня»), рассказывать подробности события и сводку дня, отмечать тревогу верной или "
    "ложной.",
    "assistant.off": "Свободные вопросы выключены (assistant.backend: none). ",
    "assistant.model_failed": "Модель не ответила ({error}). Попробуйте позже. ",
    "assistant.all_cameras": "Все камеры в этот момент, одним видео:",
    "assistant.time_approx": " (время примерное)",
    "assistant.no_video": "Видео нет: в этот момент записала только эта камера.",
    "assistant.face_ours_or_small": "Лицо здесь распознано как своё или слишком мелкое: "
    "сравнивать не с чем.",
    "assistant.no_face": "В этом событии лицо не найдено, поэтому сравнить человека с другими "
    "записями нельзя. По одежде или росту я людей не сравниваю. Могу прислать, что записали "
    "другие камеры в этот момент.",
    "assistant.number": "№{id}",
    "assistant.first_seen": "{head}: других встреч за неделю нет, это первая.",
    "assistant.seen": "{head}: всего {total} за {days}; другие встречи: {listed}{tail}.",
    "assistant.and_more": " и ещё {n}",
    "assistant.no_answer": "Не нашёл, что ответить. ",
    "assistant.marked_test": "Отметил: верно, это проверка; ложной тревогой не считается.",
    "assistant.incident_head": "Другие камеры рядом с этой тревогой:",
    "assistant.incident_none": "Другие камеры в эти минуты человека не видели.",
    "assistant.too_slow": "Не успел ответить. ",
    "assistant.err.limit": "дневной лимит вопросов исчерпан",
    "assistant.err.timeout": "не уложилась во время",
    "assistant.err.unreachable": "недоступна: {name}",
    "assistant.err.context": "вопрос и найденное не поместились в модель",
    "assistant.err.unclear": "непонятный ответ",
    "tool.bad_time": "не понял время «{text}»: нужно HH:MM, YYYY-MM-DD HH:MM или -2h",
    "tool.unknown": "нет инструмента {name}",
    "tool.no_event": "событие не указано: ответьте на сообщение с тревогой или дайте id",
    "tool.event_missing": "нет события {id}",
    "tool.identities_off": "личности по лицам выключены (people.track_unknown)",
    "tool.identity_number": "нужен номер личности, например 12",
    "tool.identity_missing": "нет личности №{n}",
    "tool.unknown_camera": "нет камеры «{name}»; камеры: {cameras}",
    "tool.whole_nobody": "около {time} ни одна камера не видела человека",
    "tool.no_clip": "{cameras}: записи за {span} нет. Камера пишет по движению, а "
    "неподвижно стоящий человек запись не запускает: кто-то мог там быть и не попасть в "
    "запись. Ближайшие записи: {nearest}.",
    "tool.nearest": "{camera} — до: {before}, после: {after}",
    "tool.nearest_none": "нет в пределах двух часов",
    "original.caption": "{camera}, {span}, как записала камера",
    "original.fitted": "{camera}, {span}, {height}p: уменьшено под лимит Telegram 50 МБ",
    "tool.mark_chat_only": "отмечать можно только из чата с ботом",
    "tool.answer_values": "answer: right, wrong или unsure",
    "tool.digest_chat_only": "сводка доступна только в чате с ботом",
    # разметка клипов по одному: /label (vidette.telegram.review)
    "review.head": "🏷 {i} из {n} · {camera} · {when}",
    "review.weak": " · слабая камера",
    "review.guess": "Похоже: {what}. {line}",
    "review.guess_bare": "Похоже: {what}.",
    "review.unsure": "Модель не уверена. {line}",
    "review.no_guess": "Догадки нет: что тут?",
    "review.answered": "✓ {what}",
    "review.kb.ok": "ок",
    "review.kb.alert": "тревога",
    "review.kb.courier": "курьер",
    "review.kb.ours": "свои",
    "review.kb.animal": "животное",
    "review.kb.other": "другое",
    "review.kb.back": "← назад",
    "review.kb.fix": "↩️ исправить",
    "review.kb.go": "Показать {n}",
    "review.which": "Что именно?",
    "review.no_guess_toast": "Догадки нет: выберите ответ",
    "review.no_alerts": "Здесь ничто не тревожит: выберите другой ответ",
    "review.already": "Уже отмечено: {what}",
    "review.gone": "Этого клипа больше нет",
    "review.failed": "Ответ не записался",
    "review.saved": "Записал: {what}",
    "review.fixed": "Исправил: {what}",
    "review.fix_pick": "Выберите верный ответ",
    "review.fix_late": "Ответу больше {hours} ч: исправить можно через vidette label apply",
    "review.write": "Напишите парой слов",
    "review.prompt": "Что там? Пару слов, например «сосед», «кот на заборе», «не знаю».",
    "review.prompt_hint": "пару слов",
    "review.empty": "🏷 Размечать нечего: черновиков нет.",
    "review.done_all": "🏷 Готово, всё размечено. Спасибо!",
    "review.done_more": "🏷 Готово, спасибо! Ещё ждут {count}: /label",
    "review.off": "Разметка в боте выключена (notifications.telegram.review).",
    "review.not_here": "Разметка идёт в другой чат этого бота.",
    "review.offer": "🏷 Ждут разметки {count}. Посмотрим {n}?",
    "review.starting": "Сейчас пришлю",
    "review.s.unlabelled": "не знаю",
    "review.s.other": "другое",
    "review.s.passer_by": "прохожий",
    "review.s.courier_at_door": "курьер",
    "review.s.visitor_at_door": "гость",
    "review.s.door_handle_attempt": "дёргает дверь",
    "review.s.lingering_at_door": "топчется у двери",
    "review.s.household_member": "свои",
    "review.s.cat": "кот",
    "review.s.dog": "собака",
    "review.s.animal": "животное",
    "review.s.car_passing": "машина проехала",
    "review.s.car_lights": "свет фар",
    "review.s.night_noise": "ночной шум",
    # --- полезность и чему она учит (ADR-0033) ---
    "kb.useful": "👍 полезно",
    "kb.not_useful": "👎 не полезно",
    "kb.fix": "↩️ исправить",
    "answer.useful": "полезно",
    "answer.not_useful": "не полезно",
    "answer.not_useful_why": "не полезно, {why}",
    "toast.why_not_useful": "Почему не полезно? Один тап",
    "toast.fix": "Выберите заново",
    "reason.error.button": "Ошибка",
    "reason.error.short": "ошибка",
    "reason.none.short": "без причины",
    "why.lowered": "Без проверки это ушло бы в сводку: похоже на тревоги, которые вам не нужны.",
    "why.rule": "Без проверки это ушло бы в сводку: правило «только в сводку».",
    "digest.lowered": " · в сводке: похоже на ненужные вам",
    "digest.ruled": " · в сводке по вашему правилу",
    "why.household": "Без проверки это ушло бы в сводку: в кадре только свои, узнаны уверенно.",
    "digest.household": " (тревога не нужна)",
    "status.useful_head": "<b>Полезность</b> отмеченных тревог: 24 ч · 7 дн",
    "status.useful_total": "Всего: {day} · {week}{inferred}",
    "status.useful_inferred": " (из них {n} по старым 👍/👎)",
    "status.useful_by": "{what}: {list}",
    "status.useful_cameras": "По камерам",
    "status.useful_scenarios": "По сценариям",
    "status.useful_times": "По времени суток",
    "status.lowered": "В сводку по вашим отметкам и правилам за 24 ч: {n}",
    "time.night": "ночь",
    "time.morning": "утро",
    "time.afternoon": "день",
    "time.evening": "вечер",
    "suggest.text": "💡 <b>Предложение</b>\n{camera}, {when}: «{scenario}». Отмечено {rated} "
    "за {days} дн., полезных ни одной ({reasons}).\nЕсли применить, такие тревоги {when} на "
    "этой камере пойдут в вечернюю сводку, а не будить. Критичные и чужих ночью это не "
    "касается.",
    "suggest.day": "днём {hours}",
    "suggest.night": "ночью {hours}",
    "suggest.applied": "✅ Применено: «{scenario}» {when} на камере {camera} теперь в "
    "сводке. Перед изменением настройки сохранены в копию.",
    "suggest.declined": "Ничего не меняю. Спрошу снова, только если отметок с тем же станет "
    "вдвое больше.",
    "suggest.failed": "Настройки не изменены: {error}",
    "suggest.undone": "↩️ Отменено: «{scenario}» {when} на камере {camera} будит, как раньше.",
    "suggest.gone": "Это предложение уже закрыто",
    "kb.apply": "✅ Применить",
    "kb.not_needed": "Не надо",
}

CATALOGS: dict[str, dict[str, str]] = {"en": EN, "ru": RU}
_current: list[str] = ["en"]


def use(language: str) -> None:
    """Speak `language` from now on (the bot's setting; English for anything unknown)."""
    _current[0] = language if language in CATALOGS else "en"


def language() -> str:
    return _current[0]


def model_language(code: str | None = None) -> str:
    """The language's English name, for prompts: "Answer in Russian"."""
    return MODEL_LANGUAGE.get(code or language(), "English")


def t(key: str, **values: object) -> str:
    """The phrase for `key` in the current language, `{placeholders}` filled in."""
    template = CATALOGS[language()].get(key)
    if template is None:
        template = EN[key]  # a KeyError here is a missing key: the catalog test finds it
    return template.format(**values) if values else template


def forms(key: str) -> list[str]:
    return t(key).split("|")


def n(key: str, count: int) -> str:
    """`count` with its noun: "1 clip", "3 clips"; «1 ролик», «3 ролика», «5 роликов»."""
    words = forms(key)
    if language() == "ru" and len(words) == 3:
        m = abs(count) % 100
        if 10 < m < 20:
            word = words[2]
        else:
            m %= 10
            word = words[0] if m == 1 else words[1] if 2 <= m <= 4 else words[2]
    else:
        word = words[0] if abs(count) == 1 else words[-1]
    return f"{count} {word}"


def ordinal(count: int) -> str:
    """ "3rd" in English, «3-й» in Russian."""
    if language() == "ru":
        return f"{count}-й"
    teen = 10 <= count % 100 <= 20
    suffix = "th" if teen else {1: "st", 2: "nd", 3: "rd"}.get(count % 10, "th")
    return f"{count}{suffix}"


def month(index: int) -> str:
    """Month 1..12 as a digest's date uses it (genitive in Russian)."""
    return forms("months")[index - 1]
