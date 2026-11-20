// Words for the app's screens, in English and Russian.
//
// The server answers in facts and codes (a camera's state, a problem's code with its
// numbers); the sentences live here. The language is the one the person picked (kept in
// this browser), else the install's (the Telegram bot's language, sent by /api/v1/setup),
// else the browser's.
//
// Copy rules: short, plain, one thing to do per problem. No jargon a person who bought a
// camera in a shop would not know, except the names of settings they must find in the
// camera's own app (RTSP).

import { useSyncExternalStore } from "react";

export type Lang = "en" | "ru";

const STORAGE_KEY = "vidette.lang";

const en = {
  "nav.events": "Events",
  "nav.cameras": "Cameras",
  "nav.people": "People",
  "nav.system": "System",
  "nav.logout": "Log out",
  "boot.loading": "Connecting…",
  "boot.unreachable.title": "No connection to Vidette",
  "boot.unreachable.text":
    "The server does not answer. Check that it is running, then try again.",
  "common.retry": "Try again",
  "common.cancel": "Cancel",
  "common.back": "Back",
  "common.close": "Close",
  "common.save": "Save",
  "common.loading": "Loading…",
  "common.offline": "No connection to the server. Showing what was loaded last.",

  "events.title": "Events",
  "events.live": "live: new events appear as they happen",
  "events.connecting": "connecting: refreshing every 10 s until live",
  "events.camera": "Camera",
  "events.all": "All cameras",
  "events.starred": "★ only",
  "events.loading": "Loading events…",
  "events.empty.starred": "No starred events yet. Tap ☆ on an event to keep it here.",
  "events.empty.quiet": "Quiet. That is the product working.",
  "events.empty.text": "Events appear when a camera sees something move.",
  "events.empty.cameras": "See how the cameras are doing",

  "cameras.title": "Cameras",
  "cameras.add": "Add a camera",
  "cameras.empty.title": "No cameras yet",
  "cameras.empty.text":
    "Add your first camera. Vidette finds it on your network, checks the picture and starts watching.",
  "cameras.error": "Could not load the cameras.",
  "cameras.cannot_add": "Cameras cannot be added yet: the folder for footage is not set up.",
  "cameras.from_config": "Set up in the config file",
  "cameras.from_frigate": "From Frigate",
  "cameras.disk": "Disk: {free} free of {total}",
  "cameras.disk_low":
    "The disk is almost full: {free} free. Recording stops below {floor}. Free up some space.",
  "cameras.judge_off":
    "Nothing looks at the clips yet: choose a model on the System page, or no alert will come.",

  "state.online": "Working",
  "state.offline": "Not working",
  "state.asleep": "Asleep",
  "state.starting": "Starting…",
  "state.paused": "Paused",
  "state.quiet": "Quiet for a long time",
  "state.unknown": "No data yet",

  "fact.last_clip": "Last clip {ago}",
  "fact.no_clip": "No clips yet",
  "fact.clips_24h": "{n} in 24 h",
  "fact.alerts_24h": "alerts in 24 h: {n}",
  "fact.picture": "{w}×{h}, {fps} fps",
  "fact.picture_nofps": "{w}×{h}",
  "fact.disk": "{used} of {cap}",
  "fact.disk_nocap": "{used} on disk",
  "fact.judge": "model answers in ~{s} s",
  "fact.restarts": "recorder restarts: {n}",

  "ago.now": "just now",
  "ago.min": "{n} min ago",
  "ago.hour": "{n} h ago",
  "ago.day": "{n} d ago",

  "action.pause": "Pause",
  "action.resume": "Resume",
  "action.rename": "Rename",
  "action.remove": "Remove",
  "action.remove.confirm":
    "Remove “{name}”? Recording stops. The clips already recorded stay on disk.",
  "action.failed": "That did not work: {error}",

  "problem.recorder_auth": "The camera does not accept the login or password.",
  "fix.recorder_auth": "Remove the camera and add it again with the right password.",
  "problem.recorder_locked": "Another program is already recording this camera.",
  "fix.recorder_locked": "Stop the old recorder for this camera, then wait a minute.",
  "problem.recorder_disk": "Recording stopped: the disk is almost full.",
  "fix.recorder_disk": "Free up space. Recording continues by itself.",
  "problem.no_ffmpeg": "ffmpeg is not installed on the server.",
  "fix.no_ffmpeg": "Install ffmpeg and restart Vidette.",
  "problem.recorder_failing": "Recording does not start.",
  "fix.recorder_failing":
    "Check that the camera is on and its password has not changed. Details are in the server log.",
  "problem.unreachable": "The camera does not answer.",
  "fix.unreachable": "Check its power and network. Its address is {host}.",
  "problem.folder_missing": "The folder with its clips was not found.",
  "fix.folder_missing": "Check the folder path in the config file.",
  "problem.no_clips": "No clips for {hours} h.",
  "fix.no_clips":
    "If something moved in front of it, check that the camera is on and looks where it should.",
  "problem.low_fps": "Few frames: {fps} per second.",
  "fix.low_fps": "Raise the frame rate in the camera's settings to 15 or more.",
  "problem.stalls": "The video arrives with pauses ({percent}% of clips).",
  "fix.stalls": "The link is weak. Check the camera's cable or Wi-Fi.",
  "problem.folder_full": "The clips folder is almost full.",
  "fix.folder_full": "Raise its size limit or let the recorder delete the oldest clips.",
  "problem.judge_slow": "The model is slow: about {seconds} s per clip.",
  "fix.judge_slow": "Alerts come late. A smaller or a cloud model answers faster.",

  "add.title": "Add a camera",
  "add.step": "Step {n} of 3",
  "add.find.title": "Where is the camera?",
  "add.find.scan": "Find cameras on my network",
  "add.find.scanning": "Looking for cameras… about 10 seconds",
  "add.find.manual": "Enter the address myself",
  "add.find.none":
    "No cameras found. Check that the camera is on and on the same network, or enter its address.",
  "add.find.again": "Look again",
  "add.find.note": "Vidette only looks inside your home network. Nothing is sent outside.",
  "add.find.failed": "The search did not work: {error}",
  "add.found.ready": "Ready",
  "add.found.rtsp_off": "Video access is off",
  "add.found.camera": "Camera",
  "add.found.rtsp_off.hint":
    "Switch RTSP on in the camera's own app, then look again. Reolink: Settings → Network → Advanced → Port Settings.",
  "add.login.title": "Camera login",
  "add.login.host": "Camera address",
  "add.login.host.hint": "Like 10.0.20.20. It is shown in the camera's app or your router.",
  "add.login.user": "Login",
  "add.login.password": "Password",
  "add.login.password.hint": "The one you set in the camera's app. It stays on this server.",
  "add.login.more": "More settings",
  "add.login.vendor": "Maker",
  "add.login.vendor.auto": "I don't know",
  "add.login.port": "Port",
  "add.login.url": "Full video address (rtsp://…), if you know it",
  "add.login.test": "Check the camera",
  "add.login.testing": "Connecting to the camera… up to 30 seconds",
  "add.name.title": "Is this the right picture?",
  "add.name.name": "Camera name",
  "add.name.name.placeholder": "Front door",
  "add.name.rotate": "Turn the picture",
  "add.name.battery": "Battery camera (sleeps between events)",
  "add.name.save": "Save and start watching",
  "add.name.saving": "Saving…",
  "add.default_name": "Camera {n}",

  "test.auth": "Wrong login or password.",
  "test.auth.fix": "Check them in the camera's app and try again.",
  "test.path":
    "The camera answers, but gives no video. The video address is unusual, or another program is watching this camera.",
  "test.path.fix": "Open “More settings” and choose the maker, or paste the full video address.",
  "test.refused": "The camera does not let us in at this address. Most likely RTSP is switched off.",
  "test.refused.fix":
    "Switch RTSP on in the camera's own app. Reolink: Settings → Network → Advanced → Port Settings.",
  "test.unreachable": "No answer from this address.",
  "test.unreachable.fix": "Check the address and that the camera is on and on the same network.",
  "test.no_video": "The camera let us in but sent no picture.",
  "test.no_video.fix": "Try again in a minute. If it repeats, restart the camera.",
  "test.no_ffmpeg": "ffmpeg is not installed on the server.",
  "test.no_ffmpeg.fix": "Install ffmpeg and restart Vidette.",
  "test.address": "This does not look like a camera address.",
  "test.address.fix": "A video address starts with rtsp://",
  "test.failed": "Could not connect to the camera.",
  "test.failed.fix": "Check the address, login and password and try again.",

  "setup.title": "Getting started",
  "setup.left": "{n} left",
  "setup.done": "Everything is set up",
  "setup.hide": "Hide",
  "setup.open": "Open",
  "setup.in_config": "Set in the config file",
  "setup.how": "How",
  "setup.optional": "optional",
  "setup.camera": "Add a camera",
  "setup.camera.done": "Cameras: {n}",
  "setup.camera.text": "Vidette finds it on your network and checks the picture.",
  "setup.judge": "Choose who looks at the clips",
  "setup.judge.done": "A model looks at every clip",
  "setup.judge.text": "A model on your own computer, or a cloud one. Without it no alert comes.",
  "setup.rules": "Say what is worth an alert",
  "setup.rules.done": "Alert rules: {n}",
  "setup.rules.text": "In plain words: “someone tries the door”, “a stranger in the yard”.",
  "setup.alerts": "Choose who gets the alerts",
  "setup.alerts.done": "Alerts reach someone",
  "setup.alerts.text": "A Telegram bot for the household, or notifications in this browser.",
  "setup.people": "Introduce the household",
  "setup.people.done": "People known: {n}",
  "setup.people.text": "A few photos, so your own people do not raise alerts.",

  "notify.title": "Who gets the alerts",
  "notify.telegram.on": "Telegram: {n} recipient(s)",
  "notify.telegram.off": "Telegram bot is not connected",
  "notify.telegram.stopped": "Telegram bot is connected but not running",
  "notify.telegram.trouble": "Telegram had trouble sending lately. Details are in the server log.",
  "notify.telegram.digest": "Evening summary at {time}, only when there is something to see",
  "notify.push": "This app's notifications: {n} browser(s)",
  "notify.push.none": "This app's notifications: nobody subscribed yet",
  "notify.other": "Also: {names}",
  "notify.nobody": "Nobody is told yet. Connect the Telegram bot or subscribe this browser below.",
  "notify.change": "Recipients are changed in the config file for now.",
} as const;

export type Key = keyof typeof en;

const ru: Record<Key, string> = {
  "nav.events": "События",
  "nav.cameras": "Камеры",
  "nav.people": "Люди",
  "nav.system": "Система",
  "nav.logout": "Выйти",
  "boot.loading": "Подключаемся…",
  "boot.unreachable.title": "Нет связи с Vidette",
  "boot.unreachable.text": "Сервер не отвечает. Проверьте, что он запущен, и попробуйте ещё раз.",
  "common.retry": "Попробовать ещё раз",
  "common.cancel": "Отмена",
  "common.back": "Назад",
  "common.close": "Закрыть",
  "common.save": "Сохранить",
  "common.loading": "Загружаем…",
  "common.offline": "Нет связи с сервером. Показано то, что загрузилось в прошлый раз.",

  "events.title": "События",
  "events.live": "на связи: новые события появляются сразу",
  "events.connecting": "подключаемся: обновляем каждые 10 с",
  "events.camera": "Камера",
  "events.all": "Все камеры",
  "events.starred": "★ только отмеченные",
  "events.loading": "Загружаем события…",
  "events.empty.starred": "Отмеченных событий пока нет. Нажмите ☆ на событии, чтобы оно осталось здесь.",
  "events.empty.quiet": "Тихо. Значит, всё работает.",
  "events.empty.text": "События появляются, когда камера видит движение.",
  "events.empty.cameras": "Посмотреть, как дела у камер",

  "cameras.title": "Камеры",
  "cameras.add": "Добавить камеру",
  "cameras.empty.title": "Камер пока нет",
  "cameras.empty.text":
    "Добавьте первую камеру. Vidette найдёт её в вашей сети, проверит картинку и начнёт следить.",
  "cameras.error": "Не удалось загрузить камеры.",
  "cameras.cannot_add": "Добавить камеру пока нельзя: не настроена папка для записей.",
  "cameras.from_config": "Настроена в файле настроек",
  "cameras.from_frigate": "Из Frigate",
  "cameras.disk": "Диск: свободно {free} из {total}",
  "cameras.disk_low":
    "Диск почти заполнен: свободно {free}. Запись остановится ниже {floor}. Освободите место.",
  "cameras.judge_off":
    "Ролики пока никто не смотрит: выберите модель на странице «Система», иначе тревог не будет.",

  "state.online": "Работает",
  "state.offline": "Не работает",
  "state.asleep": "Спит",
  "state.starting": "Запускается…",
  "state.paused": "На паузе",
  "state.quiet": "Давно тихо",
  "state.unknown": "Данных пока нет",

  "fact.last_clip": "Последний ролик {ago}",
  "fact.no_clip": "Роликов пока нет",
  "fact.clips_24h": "за сутки: {n}",
  "fact.alerts_24h": "тревог за сутки: {n}",
  "fact.picture": "{w}×{h}, {fps} кадр/с",
  "fact.picture_nofps": "{w}×{h}",
  "fact.disk": "{used} из {cap}",
  "fact.disk_nocap": "{used} на диске",
  "fact.judge": "модель отвечает за ~{s} с",
  "fact.restarts": "перезапусков записи: {n}",

  "ago.now": "только что",
  "ago.min": "{n} мин назад",
  "ago.hour": "{n} ч назад",
  "ago.day": "{n} дн назад",

  "action.pause": "Пауза",
  "action.resume": "Включить",
  "action.rename": "Переименовать",
  "action.remove": "Удалить",
  "action.remove.confirm":
    "Удалить «{name}»? Запись остановится. Уже записанные ролики останутся на диске.",
  "action.failed": "Не получилось: {error}",

  "problem.recorder_auth": "Камера не принимает логин или пароль.",
  "fix.recorder_auth": "Удалите камеру и добавьте заново с верным паролем.",
  "problem.recorder_locked": "Эту камеру уже записывает другая программа.",
  "fix.recorder_locked": "Остановите старую запись этой камеры и подождите минуту.",
  "problem.recorder_disk": "Запись остановлена: диск почти заполнен.",
  "fix.recorder_disk": "Освободите место. Запись продолжится сама.",
  "problem.no_ffmpeg": "На сервере не установлен ffmpeg.",
  "fix.no_ffmpeg": "Установите ffmpeg и перезапустите Vidette.",
  "problem.recorder_failing": "Запись не запускается.",
  "fix.recorder_failing":
    "Проверьте, что камера включена и пароль не менялся. Подробности в журнале сервера.",
  "problem.unreachable": "Камера не отвечает.",
  "fix.unreachable": "Проверьте питание и сеть камеры. Её адрес {host}.",
  "problem.folder_missing": "Папка с роликами не найдена.",
  "fix.folder_missing": "Проверьте путь к папке в файле настроек.",
  "problem.no_clips": "Нет роликов уже {hours} ч.",
  "fix.no_clips":
    "Если перед камерой было движение, проверьте, что она включена и смотрит куда нужно.",
  "problem.low_fps": "Мало кадров: {fps} в секунду.",
  "fix.low_fps": "Поднимите частоту кадров в настройках камеры до 15 и выше.",
  "problem.stalls": "Видео приходит с паузами ({percent}% роликов).",
  "fix.stalls": "Слабая связь. Проверьте кабель или Wi-Fi камеры.",
  "problem.folder_full": "Папка с роликами почти заполнена.",
  "fix.folder_full": "Увеличьте её лимит или разрешите удалять самые старые ролики.",
  "problem.judge_slow": "Модель отвечает медленно: около {seconds} с на ролик.",
  "fix.judge_slow": "Тревоги приходят с задержкой. Модель поменьше или облачная ответит быстрее.",

  "add.title": "Добавить камеру",
  "add.step": "Шаг {n} из 3",
  "add.find.title": "Где камера?",
  "add.find.scan": "Найти камеры в моей сети",
  "add.find.scanning": "Ищем камеры… около 10 секунд",
  "add.find.manual": "Ввести адрес самому",
  "add.find.none":
    "Камеры не нашлись. Проверьте, что камера включена и в той же сети, или введите её адрес.",
  "add.find.again": "Искать ещё раз",
  "add.find.note": "Vidette ищет только внутри домашней сети. Наружу ничего не уходит.",
  "add.find.failed": "Поиск не сработал: {error}",
  "add.found.ready": "Готова",
  "add.found.rtsp_off": "Доступ к видео выключен",
  "add.found.camera": "Камера",
  "add.found.rtsp_off.hint":
    "Включите RTSP в приложении камеры и поищите ещё раз. Reolink: Настройки → Сеть → Дополнительно → Настройки портов.",
  "add.login.title": "Вход в камеру",
  "add.login.host": "Адрес камеры",
  "add.login.host.hint": "Например 10.0.20.20. Он виден в приложении камеры или в роутере.",
  "add.login.user": "Логин",
  "add.login.password": "Пароль",
  "add.login.password.hint": "Тот, что вы задали в приложении камеры. Он останется на этом сервере.",
  "add.login.more": "Ещё настройки",
  "add.login.vendor": "Производитель",
  "add.login.vendor.auto": "Не знаю",
  "add.login.port": "Порт",
  "add.login.url": "Полный адрес видео (rtsp://…), если знаете",
  "add.login.test": "Проверить камеру",
  "add.login.testing": "Подключаемся к камере… до 30 секунд",
  "add.name.title": "Это та картинка?",
  "add.name.name": "Название камеры",
  "add.name.name.placeholder": "Входная дверь",
  "add.name.rotate": "Повернуть картинку",
  "add.name.battery": "Камера на батарейке (спит между событиями)",
  "add.name.save": "Сохранить и начать следить",
  "add.name.saving": "Сохраняем…",
  "add.default_name": "Камера {n}",

  "test.auth": "Неверный логин или пароль.",
  "test.auth.fix": "Проверьте их в приложении камеры и попробуйте снова.",
  "test.path":
    "Камера отвечает, но видео не даёт. Либо у видео необычный адрес, либо камеру сейчас смотрит другая программа.",
  "test.path.fix": "Откройте «Ещё настройки» и выберите производителя или вставьте полный адрес видео.",
  "test.refused": "Камера не пускает по этому адресу. Скорее всего, в ней выключен RTSP.",
  "test.refused.fix":
    "Включите RTSP в приложении камеры. Reolink: Настройки → Сеть → Дополнительно → Настройки портов.",
  "test.unreachable": "По этому адресу никто не отвечает.",
  "test.unreachable.fix": "Проверьте адрес и что камера включена и в той же сети.",
  "test.no_video": "Камера пустила, но картинку не прислала.",
  "test.no_video.fix": "Попробуйте через минуту. Если повторится, перезагрузите камеру.",
  "test.no_ffmpeg": "На сервере не установлен ffmpeg.",
  "test.no_ffmpeg.fix": "Установите ffmpeg и перезапустите Vidette.",
  "test.address": "Это не похоже на адрес камеры.",
  "test.address.fix": "Адрес видео начинается с rtsp://",
  "test.failed": "Не удалось подключиться к камере.",
  "test.failed.fix": "Проверьте адрес, логин и пароль и попробуйте снова.",

  "setup.title": "С чего начать",
  "setup.left": "осталось: {n}",
  "setup.done": "Всё настроено",
  "setup.hide": "Скрыть",
  "setup.open": "Открыть",
  "setup.in_config": "Задаётся в файле настроек",
  "setup.how": "Как",
  "setup.optional": "по желанию",
  "setup.camera": "Добавьте камеру",
  "setup.camera.done": "Камер: {n}",
  "setup.camera.text": "Vidette найдёт её в вашей сети и проверит картинку.",
  "setup.judge": "Выберите, кто смотрит ролики",
  "setup.judge.done": "Каждый ролик смотрит модель",
  "setup.judge.text": "Модель на вашем компьютере или облачная. Без неё тревог не будет.",
  "setup.rules": "Скажите, о чём сообщать",
  "setup.rules.done": "Правил тревоги: {n}",
  "setup.rules.text": "Простыми словами: «кто-то дёргает дверь», «чужой во дворе».",
  "setup.alerts": "Выберите, кому приходят тревоги",
  "setup.alerts.done": "Тревоги кому-то приходят",
  "setup.alerts.text": "Бот в Telegram для всей семьи или уведомления в этом браузере.",
  "setup.people": "Познакомьте с домашними",
  "setup.people.done": "Знакомых людей: {n}",
  "setup.people.text": "Несколько фото, чтобы на своих тревоги не приходили.",

  "notify.title": "Кому приходят тревоги",
  "notify.telegram.on": "Telegram: получателей {n}",
  "notify.telegram.off": "Бот в Telegram не подключён",
  "notify.telegram.stopped": "Бот в Telegram подключён, но не запущен",
  "notify.telegram.trouble":
    "Недавно были сбои при отправке в Telegram. Подробности в журнале сервера.",
  "notify.telegram.digest": "Вечерняя сводка в {time}, только когда есть что посмотреть",
  "notify.push": "Уведомления этого приложения: браузеров {n}",
  "notify.push.none": "Уведомления этого приложения: пока никто не подписан",
  "notify.other": "Ещё: {names}",
  "notify.nobody":
    "Пока никому. Подключите бота в Telegram или подпишите этот браузер ниже.",
  "notify.change": "Получатели пока меняются в файле настроек.",
};

const DICTS: Record<Lang, Record<Key, string>> = { en, ru };

function stored(): Lang | null {
  try {
    const value = window.localStorage.getItem(STORAGE_KEY);
    return value === "en" || value === "ru" ? value : null;
  } catch {
    return null; // private mode: the choice simply does not stick
  }
}

function browser(): Lang {
  return typeof navigator !== "undefined" && navigator.language.toLowerCase().startsWith("ru")
    ? "ru"
    : "en";
}

let picked: Lang | null = stored();
let install: Lang | null = null;
const listeners = new Set<() => void>();

function current(): Lang {
  return picked ?? install ?? browser();
}

function changed(): void {
  document.documentElement.lang = current();
  for (const listener of listeners) listener();
}

/** The person's own choice; kept in this browser. */
export function setLang(lang: Lang): void {
  picked = lang;
  try {
    window.localStorage.setItem(STORAGE_KEY, lang);
  } catch {
    // see stored()
  }
  changed();
}

/** The install's language (the bot's), used until the person picks one. */
export function setInstallLang(lang: string | null | undefined): void {
  const next = lang === "ru" || lang === "en" ? lang : null;
  if (next === install) return;
  install = next;
  changed();
}

export type Translate = (key: Key, params?: Record<string, string | number>) => string;

export function translate(lang: Lang, key: Key, params?: Record<string, string | number>): string {
  const template: string = DICTS[lang][key] ?? en[key] ?? key;
  if (!params) return template;
  return template.replace(/\{(\w+)\}/g, (whole, name: string) =>
    name in params ? String(params[name]) : whole,
  );
}

export function hasKey(key: string): key is Key {
  return key in en;
}

export function useT(): { t: Translate; lang: Lang } {
  const lang = useSyncExternalStore(
    (listener) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    current,
    current,
  );
  return { t: (key, params) => translate(lang, key, params), lang };
}

/** Sizes for people: "3.2 GB" / "3,2 ГБ". */
export function formatBytes(bytes: number, lang: Lang): string {
  const units = lang === "ru" ? ["МБ", "ГБ", "ТБ"] : ["MB", "GB", "TB"];
  let value = bytes / 1e6;
  let unit = 0;
  while (value >= 1000 && unit < units.length - 1) {
    value /= 1000;
    unit += 1;
  }
  const digits = value >= 100 || unit === 0 ? 0 : 1;
  return `${value.toLocaleString(lang, { maximumFractionDigits: digits })} ${units[unit]}`;
}

export function formatAgo(ts: number, t: Translate, now: number = Date.now() / 1000): string {
  const minutes = Math.floor((now - ts) / 60);
  if (minutes < 1) return t("ago.now");
  if (minutes < 60) return t("ago.min", { n: minutes });
  const hours = Math.floor(minutes / 60);
  if (hours < 48) return t("ago.hour", { n: hours });
  return t("ago.day", { n: Math.floor(hours / 24) });
}
