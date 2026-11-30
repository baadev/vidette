# ADR-0047: The alarm: the cameras' sirens and spotlights from the bot, on until switched off

- **Status:** accepted
- **Date:** 2026-11-30

## Context

The test deployment's two front cameras are now mains-powered Reolink cameras with a siren
and a white spotlight (`GetAbility`: `supportAudioAlarm`, `alarmAudio` and `ledControl`
permitted; the third camera, behind a battery base station, has neither in reach of
Vidette). The household asked for a button in the bot for "the alarm": one scenario for
both cameras, siren and light together, not a short burst but on until someone switches it
off. Vidette had no way to make anything happen at the house: every output was a message.

Two risks shape it. A siren is loud and public: a tap by mistake (a phone in a pocket, a
thumb on an old alert) must not set it off, and it must never be left sounding with no way
to stop it from the chat. And the camera, not the phone, is what must be right: a camera
that cannot be reached cannot sound, and the person who pressed must know.

## Decision

1. **One scenario, `alarm.cameras`.** The siren and the spotlight of every listed camera
   switch on together and stay on until someone switches them off. A camera is reached
   through its `understanding.camera_ai.cameras` entry (address, credentials file); what
   it has is read once with `GetAbility`, and a camera without a siren or a light is only
   given what it has.
2. **Asked once, switched off at once.** «🚨 Включить тревогу» (under every alert and in
   `/status`) sends a confirmation with «✅ Да, включить» and «Отмена»; «⏹ Выключить
   тревогу» needs none. Anyone the bot answers can do either.
3. **On the cameras:** the spotlight's settings are read and kept, then the spotlight on
   (`SetWhiteLed state 1`) and the siren on in its manual mode (`AudioAlarmPlay`,
   `alarm_mode "manul"`, `manual_switch 1`); off: the siren first (`manual_switch 0`),
   then the spotlight's settings put back. Cameras are switched at the same time; one that
   fails is reported by name with a short reason and the others go on.
4. **While on:** the cameras are told again every `keep_on_every` (1 minute; a firmware
   that caps a manual siren starts it again), and every recipient gets a quiet reminder
   with ⏹ every `remind_every` (5 minutes). No automatic off.
5. **Never without an off button:** the state is kept in the database (`alarm.state`) the
   moment it is switched on, before the cameras are; the status message with ⏹ is pinned
   for every recipient; a restart of the service with the alarm on tells the cameras again
   and sends the status with ⏹ anew.
6. **Kept:** who switched it and when, on the state and in `alarm.log` (the last 50
   switches, with what each camera did); system events `alarm.on` / `alarm.off` carry the
   chat and the cameras, not names. The camera's address and password never reach a
   message, a log line or an event.

## Consequences

- Vidette can now make noise at the house. The confirmation and the off button on every
  message about it are the guard; the reminder makes a forgotten alarm visible.
- Budgets: nothing while off. While on, two HTTP requests per camera a minute and a
  message every five minutes. One `GetAbility` per camera per service start.
- Not tested against the real cameras' siren or light: only their read calls (`GetAbility`,
  `GetWhiteLed`, `GetAudioAlarmV20`, `GetDevInfo`) were made during development, so as not
  to sound a siren at the house; the commands sent are the ones Reolink documents, checked
  against a stub. The first real switch is the household's.
- Tripwire: if the firmware ignores a repeated manual switch while it is sounding, or stops
  the spotlight when the siren stops, the keep-on step changes (re-trigger only after a
  `GetAudioAlarm` read says it stopped).

## Alternatives considered

- **Separate siren and light buttons per camera** — asked for first; the household then
  wanted one scenario for both cameras.
- **A timed burst (10 s) or an automatic off** — a deterrent that stops by itself stops
  while someone is still there; the household asked for manual off, with reminders instead.
- **The camera's own siren-on-detection schedule** — it sounds for whatever the camera's
  detector sees, with no person in the loop; the bot's alarm is a decision someone makes.
