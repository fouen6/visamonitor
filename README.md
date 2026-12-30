# visaMonitor — US visa appointment monitor

## 查看每分钟检查记录

Windows 任务计划程序中的 `VisaMonitor-*` 任务每分钟运行一次 [windows_minute.py](windows_minute.py)，从本机配置读取监测范围。电脑保持登录、联网、唤醒时，锁屏后也能检查。睡眠、关机、退出账号或网络中断都会产生空档。

在 PowerShell 里查看最近的检查时间、来源和新增条数（北京时间）。

```powershell
$task = Get-ScheduledTask -TaskName 'VisaMonitor-*' | Where-Object { $_.Actions.Arguments -like '*windows_minute.py*' }
$task | Get-ScheduledTaskInfo
Get-Content -LiteralPath (Join-Path $task.Actions[0].WorkingDirectory 'checks.jsonl') -Tail 10 -Encoding UTF8
```

每行代表一次实际检查。`read=ok` 表示读取了主要数据源，`new` 表示新增日期数。首次运行以已有预约成功记录为基准。公开记录中的日期只代表放号线索，实际余号要在官方系统确认。

发现新信号后，本机通过当前 Windows 用户登录的 GitHub CLI 提交公开日期和来源。[Windows 通知工作流](https://github.com/fouen6/visamonitor/actions/workflows/windows-bark.yml) 使用仓库里的 Bark 密钥推送。请保持 `gh` 登录有效。通知失败后，本机会保留待发记录并重试。普通的本机检查只写本机日志。

连续两次读取主数据源失败且本机仍能连接 GitHub 时，脚本请求云端检查 5 次。请求之间至少间隔 5 分钟。这些自动请求在 GitHub 里显示为 `workflow_dispatch`。GitHub 自身定时触发的任务标记为 `schedule`。两端各自保存去重记录，同一新号源偶尔可能分别提醒一次。

可在任务计划程序里对上述任务选择“禁用”或“启用”。暂停全部检查时，还需暂停下方云端监测工作流。

## 云端备用监测

打开 [Actions → Visa monitor · Bark](https://github.com/fouen6/visamonitor/actions/workflows/monitor.yml)，点 **Run workflow** 并选择 `main`。

| 运行模式 | 功能 |
| --- | --- |
| `monitor` | 检查公开数据，有新记录时推送并保存进度。定时任务也用这个模式。 |
| `diagnostics` | 检查数据源与筛选结果，保留上次提醒记录。 |
| `test-push` | 发送一条标有“推送测试”的 Bark 消息。 |

每轮 `monitor` 启动后立即查询一次，之后每 60 秒查一次，共查 5 次。每次查到新增信号就推送。
GitHub Actions 每 5 分钟调度一轮。两轮之间可能因平台排队出现空档。打开运行记录，展开 **Check every minute and send new alerts**，可用 `[poll 1/5]` 到 `[poll 5/5]` 的北京时间核对实际间隔。
第一次读取 QMQ 会记录已有预约成功日期，之后出现新日期或同日更新的抢位记录时发提醒。
VisaBida 每小时查询一次公开面谈日历。它首次观测到日期、最早日期变化或号源重新出现时也能触发提醒。
点开通知前往官方系统确认余号并手动预约。

进入 **Settings → Secrets and variables → Actions** 管理部署配置。

- **Secrets** 中的 `VISA_CITIES` 填一个领馆城市，`VISA_TYPE` 填一个签证类型，`VISA_BARK_KEY` 填设备密钥。
- **Variables** 中的 `VISA_NOTIFY_CHANNELS` 设为 `bark`，`VISA_VISABIDA` 设为 `true`。
- 云端入口 [scheduled.py](scheduled.py) 精确匹配城市和签证类型，检查从北京时间当天起的所有日期。
- 暂停提醒可在 **Actions → Visa monitor · Bark → ⋯ → Disable workflow** 操作。恢复时选 **Enable workflow**。[GitHub 定时任务说明](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule)

---

## Upstream CLI examples

The following examples describe the original CLI. See the table above for this fork's GitHub Actions modes.

Monitors the public **recent successful grabs** feed on [qmq.app](https://qmq.app).
When a new record matches your consulate, visa type and date cutoff, GitHub Actions
can send a phone notification through Bark, ntfy, or both. Chromium renders the
feed cards. You can use GitHub Actions and Bark's public server without a VPS or
US visa scheduling credentials.

## Optional second source — VisaBida

Set the GitHub Actions repository **Variable** `VISA_VISABIDA=true` to add
[VisaBida's public calendar](https://visabida.com/slots) to QMQ. Set
`VISA_TYPE=B1/B2` for visitor visas. Unset or false keeps QMQ alone.
For a local run after installing the dependencies:

```sh
VISA_VISABIDA=true VISA_TYPE=B1/B2 python3 monitor.py --once
```

- Works with `--once`, `--watch` and `--check`. The public calendar supplies
  only the earliest ordinary interview date per city and visa type. Blank or
  missing observations do not establish that a consulate has no slots.
- The monitor caches each attempt (including failures) for one hour in
  `state.json`, shared across checks using that state. It skips dates in the
  past and observations 24 hours old or older, using Beijing time.
  No credentials, private API, or extension are needed.
- QMQ and VisaBida send separate batches labeled with their source, even
  for identical dates. Each source remembers its own city/visa/date history.
  Existing unlabelled history is treated as QMQ. A new state silently captures a baseline.
  Enabling the calendar with existing history may alert on unseen dates.
  Status checks can update the cache without marking dates as alerted.
- VisaBida alerts include the observation time. ntfy opens the official
  booking site for batches including VisaBida. Verify availability there.
  One failed source leaves the other active. QMQ freshness checks remain
  independent. See [data notes](https://visabida.com/data-methodology)
  and [terms](https://visabida.com/terms.html) before enabling.

### What an alert looks like

Bark sends one notification per new batch. Each consulate and visa type shows its
earliest date and, when applicable, how many dates were found in the batch.

```
上海美签发现新号源！
来源：QMQ
签证类型：B1/B2
领事馆：上海
可预约日期：2027-01-15
请尽快进入官网查看并预约。日期以官网为准。
```

Tapping the Bark notification opens [US Visa Scheduling](https://www.usvisascheduling.com/).
The date comes from a third-party release signal. Check the official site for
current availability. ntfy keeps its date list, click-through to qmq.app, repeat
count and optional e-mail copy.

### On-demand status check

Status shows recent grab dates for each watched location, including dates past
the cutoff, and marks qualifying locations with ✓. It sends one push per
selected channel and leaves the alert history alone. `emergency-status` and
`--emergency` remain aliases for status because the public feed has no emergency
slot tag.

| From | How |
|------|-----|
| Your phone | Send `status` to your ntfy topic while the local watcher is running with ntfy enabled |
| Terminal | `python3 monitor.py --check` |

## Test Bark from the CLI

Set `VISA_BARK_KEY` in your local environment and choose `VISA_NOTIFY_CHANNELS=bark`.
Use `python3 monitor.py --test-push` to verify delivery. The phone must allow Bark notifications.

## Set up ntfy (optional)

Install [ntfy for iOS](https://apps.apple.com/app/ntfy/id1625396347) or
[Android](https://play.google.com/store/apps/details?id=io.heckel.ntfy).
Generate a private topic with `echo "visamonitor-$(openssl rand -hex 8)"`,
subscribe to that topic in the app and set the repository secret
`VISA_NTFY_TOPIC` to its value. Anyone who knows an unprotected topic can read
or send its messages, so treat the name as a secret.

If `VISA_NOTIFY_CHANNELS` is unset or empty, ntfy is used as before. Choose
`bark,ntfy` to send to both. Each channel runs independently. To have ntfy forward
release alerts by e-mail, optionally set the repository secrets `VISA_EMAIL` and
`VISA_NTFY_TOKEN` (an access token from [your ntfy account](https://ntfy.sh/account)).
Only the first ntfy copy requests e-mail. If it fails, the copy is retried
without e-mail forwarding. The [token setup script](scripts/set-ntfy-token.sh)
is available for the optional local launchd watcher.

## Configuration

| Environment variable | Purpose and default |
|----------------------|---------------------|
| `VISA_NOTIFY_CHANNELS` | `ntfy` (default), `bark`, or `bark,ntfy` |
| `VISA_BARK_KEY` | Bark device key. Required for Bark. Use a GitHub Secret. |
| `VISA_BARK_SERVER` | Server base URL, without the device key or `/push`. Default `https://api.day.app`. Use HTTPS for remote servers. |
| `VISA_BARK_LEVEL` | `timeSensitive` (default), `active`, `passive` or `critical` |
| `VISA_CITIES` | Comma-separated consulate names as shown in the feed. Default `广州,北京,上海,沈阳,武汉`. |
| `VISA_TYPE` | Visa badge prefix, case-sensitive. Default `H-1B`. |
| `VISA_CUTOFF` | Last qualifying interview date (inclusive, ISO `YYYY-MM-DD`). Default 60 days ahead. |
| `VISA_PUSH_REPEAT` | Number of ntfy copies per release alert (default 6). |
| `VISA_PUSH_INTERVAL` | Seconds between ntfy copies (default 5). |
| `VISA_BURST_MINUTES` | Minutes of the hour to poll faster (default `0,30`, local `--watch` only). |
| `VISA_BURST_WINDOW` | Seconds on either side of a burst minute (default 60, local only). |
| `VISA_BURST_INTERVAL` | Seconds between checks during a burst (default 10, local only). |

The public feed supplies city, visa badge, date and record age. The older grid
settings `VISA_DESC`, `VISA_DESC_BY_CITY`, `VISA_INCLUDE_EMERGENCY` and
`VISA_EMERGENCY_TYPES` do not affect the current monitor. The original grid
implementation is archived in `monitor_v1_grid_backup.py`.

## Run it locally (optional)

A real Bark push test requires Python 3 and a Bark device key. Run this from
the repository root. It reads the key without echoing it or adding it to shell
history. Lock the iPhone before pressing Enter.

```bash
bash -c '
  read -rsp "Bark device key: " VISA_BARK_KEY && [ -n "$VISA_BARK_KEY" ] || exit 1
  printf "\n"
  export VISA_BARK_KEY
  VISA_NOTIFY_CHANNELS=bark VISA_BARK_SERVER=https://api.day.app \
    VISA_BARK_LEVEL=timeSensitive VISA_CITIES=上海 VISA_TYPE=B1/B2 \
    VISA_CUTOFF=2027-01-31 python3 monitor.py --test-push
'
```

For a local feed check, install the browser dependencies and set your search
and notification environment variables before running:

```bash
python3 -m pip install -r requirements.txt
python3 -m playwright install chromium
python3 monitor.py --once
```

Run the automated tests with `python3 -m unittest discover -s tests -v`. They
mock both notification providers and do not send a device notification.

## Faster: near-real-time watch mode

GitHub Actions runs five checks a minute apart per scheduled batch. For continuous checking, run the
built-in **watch loop** on an always-on machine (your Mac, or a small VPS). It
keeps one browser open and re-checks every ~60s:

```bash
VISA_NTFY_TOPIC=YOUR_TOPIC python monitor.py --watch 60   # every ~60s
```

Notes and trade-offs:
- **Feed refresh:** the watcher reloads qmq.app and extracts the public feed on
  each check.
- **Needs an always-on process** — unlike the GitHub cron, it dies if the
  machine sleeps/closes. Run it under `caffeinate`, `tmux`, `nohup`, or a
  launchd/systemd service.
- **Burst polling:** consulates release slots on the hour and half hour, and a
  released slot can be taken within seconds — a flat 60s poll samples those
  critical moments at random. So within `VISA_BURST_WINDOW` seconds of each
  `VISA_BURST_MINUTES` mark the loop switches to `VISA_BURST_INTERVAL`
  (default: ~10 checks across `:29–:31` and `:59–:01`, vs ~2 before), then
  returns to the normal interval. Minutes-of-the-hour are timezone-independent
  for whole-hour offsets, so `:30` local is `:30` at the consulate.
- **Be gentle:** don't go below ~30–60s outside burst windows. qmq is behind Cloudflare (Error 1015
  rate-limiting); aggressive reloads from one IP can get you temporarily
  blocked. The loop adds small random jitter and survives transient blocks.

The local watcher and GitHub Actions each have their own state. Running both
against the same feed can produce two alerts for one release signal.

### Run the watcher 24/7 on your Mac (launchd)

A launchd agent ([`launchd/com.visamonitor.f1.plist`](launchd/com.visamonitor.f1.plist))
runs the watcher under `caffeinate`, starts it at login, and restarts it if it
dies.

The committed file is a **template** with `__PYTHON__` / `__PROJECT__` /
`__TOPIC__` placeholders, so your real paths and push topic are never committed.
Install substitutes them into `~/Library/LaunchAgents/` (outside the repo):

```bash
TOPIC="your-private-topic"                 # same value as your VISA_NTFY_TOPIC secret
PROJECT="$(pwd)"                           # run this from your clone
PYTHON="$(command -v python3)"             # must have playwright installed

sed -e "s#__PYTHON__#$PYTHON#g" \
    -e "s#__PROJECT__#$PROJECT#g" \
    -e "s#__TOPIC__#$TOPIC#g" \
    launchd/com.visamonitor.f1.plist > ~/Library/LaunchAgents/com.visamonitor.f1.plist

launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.visamonitor.f1.plist
launchctl enable  gui/$(id -u)/com.visamonitor.f1
```

Manage it:

```bash
# status (look for "state = running" and a pid)
launchctl print gui/$(id -u)/com.visamonitor.f1 | grep -E 'state|pid'

# live logs
tail -f watch.log            # checks + alerts
tail -f watch.err.log        # errors

# restart after editing the INSTALLED plist (e.g. change interval / cutoff).
# Edit ~/Library/LaunchAgents/... directly -- do NOT copy the template over it,
# that would overwrite your real paths/topic with placeholders.
launchctl bootout   gui/$(id -u)/com.visamonitor.f1
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.visamonitor.f1.plist

# stop + uninstall completely
launchctl bootout gui/$(id -u)/com.visamonitor.f1
rm ~/Library/LaunchAgents/com.visamonitor.f1.plist
```

**Change what it watches:** edit the `EnvironmentVariables` (city / visa /
cutoff / topic) or the `--watch 60` interval in
`~/Library/LaunchAgents/com.visamonitor.f1.plist`, then run the restart block above.

**Caveats:**
- It's a **login agent** — it starts when you're logged in, not at a pre-login
  boot screen. `caffeinate -i` blocks *idle* sleep, but **closing the lid on
  battery still sleeps** the Mac (macOS limitation); it resumes on wake.
- To edit config you change the installed plist under `~/Library/LaunchAgents/`
  (the copy in the repo is just the template).

## Pause / stop

Repo → **Actions → Visa monitor · Bark → ⋯ → Disable workflow**. Re-enable anytime.
(GitHub also auto-pauses scheduled workflows after 60 days with no repo commits.)

---

## Honest limitations

- **Release signals.** The feed records dates other users grabbed. Availability
  can change before you open the official site.
- **Timing drift.** GitHub may delay scheduled jobs under load. See the actual times in the Actions run history.
- **Deduplication.** In the local CLI, once a city, visa badge and date enter `state.json`, the same
  record stays suppressed even if it disappears from the feed and later returns.
  Dates more than 180 days in the past are pruned. The Actions cache carries
  state across runs. A missing cache starts a new baseline.
- **Delivery failures.** Bark makes up to three attempts for transient failures.
  The monitor then records the feed record as seen, so a failed channel is not
  replayed on later runs. If a request timed out after the server accepted it, a
  retry may result in a duplicate. Check the channel logs for delivery errors.
- **Cloudflare.** If datacenter IPs get blocked, see Troubleshooting.

## Troubleshooting

- **`SCRAPE_FAILED (cloudflare)` every run** — GitHub’s shared IPs are blocked.
  Options: (a) run it locally instead (a launchd/cron job on your Mac uses your
  home IP), or (b) route Chromium through a residential proxy. Ask and this can
  be wired in.
- **`SCRAPE_FAILED (timeout)` occasionally** — a slow render; harmless, the next
  run retries. If it’s *every* run, the site layout may have changed.
- **`EXTRACT_FAILED`** — the monitor could not read feed cards. Check whether the
  site layout changed.
- **No notification** — check `VISA_NOTIFY_CHANNELS` and run `test-push`. For
  Bark, confirm the device key, base URL and iOS notification settings. For
  ntfy, confirm `VISA_NTFY_TOPIC` and the corresponding app subscription.
