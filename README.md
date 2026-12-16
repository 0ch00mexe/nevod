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
| **Прямые ссылки** | Любые `http://` и `https://` файлы | Определение имени из `Content-Disposition`, докачка |

---

## 02 // Возможности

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
nevod -f links.txt -o ~/Downloads -p "Проект_Альфа" -j 3
nevod --self-test
nevod --version
```

---

## 05 // Тесты

```bash
python3 -m unittest discover -s tests -v
python3 -m nevod --self-test
```
