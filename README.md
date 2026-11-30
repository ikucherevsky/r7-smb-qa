# Р7 Офис · тест сохранения по SMB

Стенд запускает Samba на Debian. Для сценария GNOME используйте GVFS/FUSE, для контрольного прогона — Linux CIFS. Автотест открывает синтетические DOCX в десктопном Р7 Офис, редактирует текст через CDP, вызывает команды сохранения через X11 и читает результат с шары. Прогон создаёт автономный HTML-отчёт и возвращает код 1 при ошибке.

## 1. Подготовить Debian и SMB

Понадобятся Debian с рабочим столом **X11** и установленный десктопный Р7 Офис. [Установка Р7 Офис на Debian](https://support.r7-office.ru/desktop-editors/install/linux_install_de/install_r7_de_ubuntu_debian/).

### Профиль GNOME/GVFS

Диагностика рабочего места показала, что файл открывается через `gvfsd-smb` и проекцию `gvfsd-fuse` текущего пользователя. В лабораторном профиле Samba слушает только loopback на TCP/445, требует подпись SMB2 и различает регистр имён. Верхняя граница SMB 2.1 выбрана для стенда. Точный диалект исследованного подключения остался неизвестен. [Документация GVFS](https://manpages.debian.org/trixie/gvfs-common/gvfs.7.en.html). [Параметры Samba](https://www.samba.org/samba/docs/current/man-html/smb.conf.5).

```bash
sudo apt-get update
sudo apt-get install samba smbclient gvfs gvfs-backends gvfs-fuse libglib2.0-bin util-linux curl xdotool xclip python3 python3-docx python3-websocket
sudo ss -ltnp 'sport = :445'
sudo bash lab-smb.sh gvfs
```

Для локального профиля освободите TCP/445 на отдельной тестовой машине, если его уже занимает Samba. Введите тестовый пароль `r7smbqa`. В терминале той же графической сессии, в которой будет работать Р7, подключите шару и создайте вложенный тестовый каталог:

```bash
gio mount smb://127.0.0.1/r7qa
share_path="$XDG_RUNTIME_DIR/gvfs/smb-share:server=127.0.0.1,share=r7qa"
mkdir -p "$share_path/Тест SMB"
findmnt -T "$share_path/Тест SMB"
```

В диалоге или приглашении GIO укажите имя `r7smbqa`, рабочую группу `WORKGROUP` и тестовый пароль. Если имя точки отличается, посмотрите `gio mount -l` и содержимое `"$XDG_RUNTIME_DIR/gvfs"`. Ожидаемый тип ФС — `fuse.gvfsd-fuse`.

На рабочем месте с Kerberos SSO используйте выданный администратором тестовый URI и действующую пользовательскую сессию. Проверьте билет через `klist`, подключение через `gio mount -l` и передайте тесту POSIX-путь к выделенному каталогу под GVFS. Запускайте Р7 и агент от того же пользователя, без `sudo`, с доступом к его D-Bus и X11. Локальный сервер использует тестовый пароль Samba. Проверка Kerberos, KCM и доменных ACL требует доменной среды.

### Контрольный профиль CIFS

```bash
sudo apt-get update
sudo apt-get install samba smbclient cifs-utils util-linux curl xdotool python3 python3-docx python3-websocket
sudo bash lab-smb.sh
```

Введите тестовый пароль пользователя Samba `r7smbqa` дважды. Оставьте этот терминал открытым. Экземпляр слушает `127.0.0.1:1445`, требует SMB 3 и хранит тестовые файлы в `/var/lib/r7-smb-qa/share`. Скрипт создаёт отдельную системную учётную запись и отдельную конфигурацию Samba. [Параметры Samba](https://www.samba.org/samba/docs/current/man-html/smb.conf.5).

Во втором терминале проверьте доступ и смонтируйте ресурс. Обе команды запросят тот же пароль.

```bash
smbclient //127.0.0.1/r7qa -p 1445 -m SMB3 -U r7smbqa -c ls
sudo mkdir -p /mnt/r7-smb-qa
sudo mount -t cifs //127.0.0.1/r7qa /mnt/r7-smb-qa \
  -o "username=r7smbqa,port=1445,vers=3.0,uid=$(id -u),gid=$(id -g),file_mode=0600,dir_mode=0700,cache=none"
findmnt -T /mnt/r7-smb-qa
```

## 2. Подключить AI-агента через CDP

Закройте открытый экземпляр Р7 Офис, сохраните рабочие документы и запускайте тест в отдельной графической сессии с английской раскладкой. Выполните из терминала этой сессии от обычного пользователя:

```bash
r7-office --ascdesktop-support-debug-info --remote-debugging-port=9222 --remote-debugging-address=127.0.0.1
```

Если команды `r7-office` нет, проверьте `/opt/r7-office/desktopeditors/DesktopEditors` и используйте этот путь для запуска и аргумента теста `--editor`. Флаг `--ascdesktop-support-debug-info` включает режим DevTools по инструкции вендора. Доступность CDP проверяйте отдельно для установленной сборки. [Отладка Р7 Офис на Linux](https://support.r7-office.ru/desktop-editors/developers-de/debugging-de/debugging-linux/).

```bash
ss -ltnp 'sport = :9222'
curl -fsS http://127.0.0.1:9222/json/list | python3 -m json.tool
```

Проверьте, что порт CDP слушает только loopback. Если CDP не отвечает, убедитесь, что старый экземпляр закрыт, командная строка запустила Р7 с указанными флагами и порт свободен. Если порт слушает на внешнем интерфейсе, остановите экземпляр перед продолжением. DevTools через контекстное меню может работать в сборке, которая не поднимает CDP.

Агент выбирает цель `type: page` по заголовку или URL и подключается к её `webSocketDebuggerUrl`. Откройте тестовый DOCX и выполните пробу из корня репозитория:

```bash
python3 - <<'PY'
from cdp import Page, targets

for target in targets(9222):
    with Page(target, 9222) as page:
        context = page.editor_context()
        if context is not None:
            print(target["id"], target["title"],
                  page.evaluate("Boolean(window.AscCommon?.g_inputContext)", context))
PY
```

Клиент `cdp.py` использует `Page.getFrameTree` и события `Runtime.executionContextCreated` для выбора контекста `frameEditor`. Для нативных диалогов запускайте агент или тест в той же X11-сессии, где открыт Р7, с доступом к её `DISPLAY` и Xauthority. Для удалённого просмотра CDP можно пробросить порт через SSH:

```bash
ssh -N -L 127.0.0.1:9222:127.0.0.1:9222 user@debian
```

## 3. Запустить автотест и открыть отчёт

Во время прогона оставьте фокус тестовой сессии агенту. Для GVFS запустите тест из той же графической сессии после подключения CDP:

```bash
python3 qa.py --backend gvfs --mount "$share_path/Тест SMB" --timeout 60 --report reports/gvfs.html
```

Для контрольного прогона через CIFS используйте ASCII-путь к точке монтирования:

```bash
python3 qa.py --report reports/report.html
xdg-open reports/report.html
```

| Сценарий | Ожидаемый результат |
| --- | --- |
| Открыть DOCX с шары, дописать маркер и нажать Ctrl+S | В DOCX по исходному пути на шаре присутствуют исходный текст и уникальный маркер. |
| Открыть локальный DOCX, дописать маркер и выбрать «Сохранить как» | Новый DOCX на шаре содержит исходный текст и маркер. В GVFS проверяется имя с кириллицей. SHA-256 исходного локального DOCX совпадает со значением до операции. |

В диагностике на GVFS большое потоковое чтение возвращало `EINVAL`. Для сверки сохранённого DOCX тест читает файл блоками по 64 КиБ и разбирает ZIP во временном локальном файле. Задержки отражаются в длительности сценариев. Для медленного ресурса увеличьте `--timeout`.

Отчёт содержит статус, длительность и подробности каждого сценария. Для непройденного этапа подготовки у сценариев будет статус `SKIP`. Сетевые документы сохраняются на шаре с идентификатором прогона. В тесте «Сохранить как» предполагается, что диалог открывается поверх редактора и фокус сразу находится в поле имени файла. Если сборка использует другое название диалога, передайте регулярное выражение через `--dialog-title`. Проверьте доступные параметры командой `python3 qa.py --help`. [Горячие клавиши Р7 Офис](https://support.r7-office.ru/desktop-editors/documens/helpful-hints/sochetanija-klavish-2/).

GitHub Actions проверяет запуск обоих профилей Samba на Debian 13, запись, переименование и чтение файла с кириллическим именем через SMB, обработку DOCX и HTML-отчёт при ошибке подготовки. Для сквозного прогона нужны установленный Р7 Офис, X11 и смонтированный ресурс.

После прогона закройте тестовые документы, отключите лабораторный ресурс командой `gio mount -u smb://127.0.0.1/r7qa` для GVFS или `sudo umount /mnt/r7-smb-qa` для CIFS и остановите Samba через Ctrl+C в первом терминале.
