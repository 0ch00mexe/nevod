<p align="center">
  <img src=".github/assets/nevod.svg" width="96" height="96" alt="Nevod icon">
</p>

<h1 align="center">Невод (<code>nevod</code>)</h1>

<p align="center">
  Локальный пакетный загрузчик файлов и папок по публичным ссылкам из облачных хранилищ.<br>
  <b>Linux · macOS · Windows</b> — без телеметрии, без подписок, без браузерных ограничений на архивы.
</p>

<p align="center">
  Часть линейки локальных утилит <code>0ch00mexe</code> вместе с
  <a href="https://github.com/0ch00mexe/lazarus">Lazarus</a> и
  <a href="https://github.com/0ch00mexe/kovcheg">Kovcheg</a>.
</p>

---

<p align="center">
  <img src=".github/assets/screenshot-dark.png" alt="Nevod — Dark theme" width="92%">
</p>

<details>
<summary>Светлая тема (Light)</summary>
<p align="center">
  <img src=".github/assets/screenshot-light.png" alt="Nevod — Light theme" width="92%">
</p>
</details>

---

## 01 // Поддерживаемые облака

| Сервис | Поддерживаемые ссылки | Особенности |
|---|---|---|
| **Облако Mail.ru** | `cloud.mail.ru/public/...` | Файлы и вложенные папки целиком (рекурсивно, с пагинацией) |
| **Яндекс Диск** | `disk.yandex.ru/d/...`, `/i/...`, `yadi.sk/...` | Официальное публичное API, вложенные папки |
| **Google Диск** | `drive.google.com/drive/folders/...`, `/file/d/...`, `docs.google.com/...` | Вложенные папки, обход подтверждения, экспорт Docs/Sheets/Slides |
| **Dropbox** | `dropbox.com/scl/fo/...`, `/s/...`, `/sh/...` | Файлы и безопасная распаковка папок |
| **MEGA** | `mega.nz/file/...#KEY`, `mega.nz/folder/...#KEY`, `#!...`, `#F!...` | Потоковая расшифровка `AES-128-CTR` + проверка целостности `CBC-MAC` |
| **WeTransfer** | `we.tl/...`, `wetransfer.com/downloads/...` | Короткие ссылки, файлы и безопасная распаковка архивов |
| **MediaFire** | `mediafire.com/file/...`, `/folder/...` | Одиночные файлы и вложенные папки целиком |
| **Pixeldrain** | `pixeldrain.com/u/...`, `/l/...` | Одиночные файлы и альбомы/списки через официальное API |
| **Gofile** | `gofile.io/d/...` | Автоматическая гостевая сессия и вложенные папки |
| **GitHub Releases** | `github.com/<owner>/<repo>/releases...` | Скачивание всех файлов релиза в папку `<repo>-<tag>` |
| **YouTube / VK / Rutube / Vimeo / Twitch / TikTok / SoundCloud** | Видео, Shorts, плейлисты и треки | Выбор качества (`BEST`, `1080p`, `720p`, `AUDIO`), плейлист в папку с нумерацией `01 - ...` |
| **Прямые ссылки** | Любые `http://` и `https://` файлы | Определение имени из `Content-Disposition`, докачка |

---

## 02 // Возможности

- **Режим «Разведка» (`ПРОВЕРИТЬ` / `--check`):** опрашивает все ссылки без скачивания, показывает число файлов, общий вес, свободное место на диске и сразу отсеивает битые ссылки (при последующем запуске «Скачать» кэш разведки переиспользуется мгновенно).
- **Ограничитель скорости (`МБ/с`):** потокобезопасный token-bucket лимитер на всю очередь, чтобы тяжёлые пачки не мешали созвонам и работе.
- **Единый пул потоков:** заданное число потоков равномерно загружает файлы по всей очереди — будь то одна большая папка или 30 одиночных ссылок.
- **Автоманифест (`MANIFEST.txt` + `SHA256SUMS.txt`):** по галочке записывает в папку проекта отчёт по источникам, размерам и SHA-256 хэшам (совместим с `sha256sum -c`).
- **Пакетная работа со списками:** вставка 20–30+ ссылок в окно, загрузка из `.txt` или перетаскивание `.txt` прямо в окно (строки с `#` игнорируются, дубли убираются).
- **Точное сохранение структуры:** каждая расшаренная папка сохраняется под своим оригинальным именем со всей внутренней вложенностью; при необходимости всю пачку можно объединить в общую подпапку проекта.
- **Устойчивость к битым ссылкам:** удалённые, закрытые или битые ссылки не останавливают очередь — для каждой выводится понятная причина, доступна кнопка **«ПОВТОРИТЬ ОШИБКИ»** и выгрузка **«ОТЧЁТ ПО БИТЫМ»** (`broken_links.txt`).
- **Докачка и пропуск:** уже скачанные файлы пропускаются по размеру; прерванные загрузки докачиваются (`.part`).
- **Дизайн `0ch00mexe`:** матовый монохром, тёмная и светлая темы, десктоп-окно + консольный режим (`CLI`).

---

## 03 // Безопасность

Подробная модель угроз описана в [`SECURITY.md`](SECURITY.md):

- **Zero Telemetry:** утилита обращается только к облакам из переданных ссылок.
- **Защита от SSRF и редиректов:** блокировка локальных/приватных/metadata IP (включая IPv4-mapped IPv6), ручная проверка каждого редиректа, запрет понижения `HTTPS → HTTP`, whitelist доверенных CDN-доменов провайдеров.
- **Защита файловой системы:** блокировка Path Traversal (`../`, Windows drive), Symlink Escape, Zip Slip, Zip Bomb, Unicode BiDi-спуфинга (`U+202E`) и зарезервированных имён Windows.
- **Криптографическая проверка MEGA:** каждый файл проверяется по chunked CBC-MAC; при повреждении или подмене хотя бы одного бита файл отклоняется.
- **Защита ключей и конфигов:** ключи `#key` и query-токены скрываются (`[REDACTED]`) в логах и истории; локальные файлы конфига хранятся с правами `0600` (`0700` на каталог).

---

## 04 // Скачать и запустить

### Готовые сборки (Windows / macOS / Linux)

Скачайте бинарник для своей ОС на странице **[Releases](https://github.com/0ch00mexe/nevod/releases/latest)**:
- **Windows:** `Nevod-Windows.exe`
- **Linux:** `Nevod-Linux` (`chmod +x Nevod-Linux && ./Nevod-Linux`)
- **macOS:** `Nevod-macOS.zip` (`Nevod-macOS.app`)
- Контрольные суммы: `SHA256SUMS.txt`

### Из исходников (Python 3.10+)

```bash
git clone https://github.com/0ch00mexe/nevod.git
cd nevod
pip install -r requirements.txt
python3 -m nevod
```

Или установка как системной команды:

```bash
pip install .
nevod
```

### Консольный режим (CLI)

```bash
# Проверка ссылок, веса и места на диске без скачивания
nevod --check -f links.txt

# Скачивание в проект с лимитом 15 МБ/с, качеством 1080p и MANIFEST.txt + SHA256SUMS.txt
nevod -f links.txt -o ~/Downloads -p "Проект_Альфа" -j 4 --limit-mbps 15 --quality 1080p --manifest

# Вытянуть плейлист YouTube только аудио (MP3/M4A)
nevod "https://www.youtube.com/playlist?list=..." --quality audio

nevod --self-test
nevod --version
```

---

## 05 // Тесты

```bash
python3 -m unittest discover -s tests -v
python3 -m nevod --self-test
```
