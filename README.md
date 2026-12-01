# claude-telegram-bot

휴대폰 텔레그램으로 내 PC 의 **Claude Code** 세션에 일을 시키고, 결과를 텔레그램으로 받는 브리지예요.
(Use Telegram on your phone to instruct the Claude Code sessions on your PC and get the results back.)

- 내 채팅 하나만 받아요. 다른 사람이 봇에 보내도 무시해요.
- 파이썬 표준 라이브러리만 써요(의존성 없음). Linux + systemd 사용자 서비스.
- 열린 세션이 듣고 있으면 바로 처리하고, 작업 중이면 큐에 넣어요. 세션이 없으면 마지막 세션을 자동으로 다시 열어 처리해요.

```
텔레그램 메시지 ──> 서비스(claude-telegram-bot, 상시 실행) ──> inbox/ 에 저장
                          │
                          ├─ 듣는 세션 있음(wait 실행 중) ─> 그 세션이 바로 읽고 "읽었어요" 답장 → 작업 → 결과 답장
                          ├─ 작업 중인 세션 있음 ─────────> "작업 중이라 큐에 넣었어요" → 그 턴이 끝나면 처리
                          └─ 듣는 세션도, 작업 중인 세션도 없음 ─> 마지막 세션을 헤드리스로 자동 재개
                                                               (그 세션이 터미널에 열려 있으면 복사본으로)
```

## 준비물

- Linux, systemd(`systemctl --user` 가 동작해야 해요), `python3` 3.8 이상, `curl`
- [Claude Code](https://docs.claude.com/en/docs/claude-code) 설치(`claude` 명령)
- 텔레그램 봇 하나: 텔레그램에서 **@BotFather** → `/newbot` → 이름 정하기 → 토큰 받기

PC 를 여러 대 쓰면 봇도 PC 마다 하나씩 만들어요 → [PC 마다 봇 연결하기](#pc-마다-봇-연결하기).

## PC 마다 봇 연결하기

스크립트를 고칠 곳은 없어요. **봇 토큰만 PC 마다 다르게 넣으면** 돼요. 토큰은 저장소가 아니라 그 PC 의
`~/.config/claude-telegram-bot/bot_token` 에만 저장되고, 서비스 · 훅 · CLI 가 모두 이 파일을 읽어요.

1. **봇 만들기(PC 하나에 봇 하나)** — 텔레그램에서 @BotFather → `/newbot`
   - 표시 이름: 아무거나(예: `Office PC Claude`)
   - 사용자 이름: `_bot` 으로 끝나야 하고 전 세계에서 하나(예: `myname_office_claude_bot`)
   - BotFather 가 주는 토큰(`123456789:AA...`)을 복사해 둬요. 토큰은 비밀번호예요.
2. **그 PC 에서 설치** — `./install.sh` → 토큰 붙여넣기 → 안내가 나오면 텔레그램에서 **그 봇**에게 `hello` 보내기.
   채팅 id 는 이때 자동으로 찾아요(직접 넣으려면 `--chat-id`).
3. **확인** — 텔레그램에서 그 봇에게 `/status` → 바로 답이 오면 연결 끝. PC 에서는 `claude-telegram bot` 으로 어느 봇에 연결됐는지 봐요.

여러 PC 를 쓰면 텔레그램에 PC 마다 대화방이 하나씩 생겨요(봇 = PC). 어느 PC 에 시킬지는 그 봇의 대화방에 보내는 것으로 정해요.

| 하고 싶은 것 | 방법 |
|---|---|
| 처음 연결 | `./install.sh` |
| 다른 봇으로 바꾸기(토큰 유출 · 봇 새로 만듦) | `./install.sh --reset-bot` — 토큰을 다시 묻고 채팅 id 를 다시 찾아요. 받은 메시지는 남아요 |
| 토큰을 파일로 넣기(자동화) | `./install.sh --token-file ~/token.txt --chat-id 123456789` |
| 토큰만 새로 발급(같은 봇) | BotFather `/revoke` → `./install.sh --reset-bot` |
| 지금 연결된 봇 보기 | `claude-telegram bot` |

> ⚠ **같은 봇(토큰)을 두 PC 에 넣지 마세요.** 텔레그램은 봇 하나의 메시지를 한 곳에서만 받아 가게 해서(getUpdates),
> 두 PC 가 서로 메시지를 뺏고 로그에 `409 Conflict` 가 나요.

## 설치

```bash
git clone <this repo> && cd ai-agents-claude-telegram-bot
./install.sh
```

설치 스크립트가 하는 일:

1. 준비물을 확인해요.
2. 봇 토큰을 물어봐요(입력은 화면에 안 보여요). `~/.config/claude-telegram-bot/bot_token` 에 권한 600 으로 저장해요.
3. **채팅 id 를 자동으로 찾아요**: 텔레그램에서 방금 만든 봇에게 아무 메시지(예: `hello`)나 보내면 돼요.
4. 코드를 `~/.local/share/claude-telegram-bot/` 에, 관리 명령 `claude-telegram` 을 `~/.local/bin/` 에 설치해요.
5. systemd 사용자 서비스 `claude-telegram-bot.service` 를 등록하고 켜요(부팅 때도). 가능하면 linger 를 켜서 로그인하지 않아도 돌게 해요.
6. Claude Code 훅 4개를 `~/.claude/settings.json` 에 넣어요(원래 설정은 백업, 다른 훅은 그대로).

옵션:

| 옵션 | 뜻 |
|---|---|
| `--token-file F` | 토큰을 묻지 않고 파일 F 에서 읽음 |
| `--chat-id N` | 채팅 id 를 찾지 않고 N 을 씀 |
| `--lang en` | 봇이 보내는 자동 답장을 영어로(기본 `ko`) |
| `--no-autoresume` | 세션이 없을 때 자동 재개하지 않음 |
| `--no-hooks` | `~/.claude/settings.json` 을 건드리지 않음(훅은 직접 추가) |
| `--reset-bot` | 다른 봇으로 바꾸기: 토큰을 다시 묻고 채팅 id 를 다시 찾음(받은 메시지는 남김) |

다시 실행해도 안전해요. 토큰 · 채팅 id · 설정 · 받은 메시지는 그대로 두고 코드 · 서비스 · 훅만 새로 고쳐요.
업데이트 = `git pull && ./install.sh`.

## 사용법

### 텔레그램에서

| 보내는 것 | 결과 |
|---|---|
| 아무 글 | Claude 에게 지시. 세션이 받으면 "읽었어요. 처리 시작할게요." 답장 후 작업, 끝나면 결과를 그 메시지에 답장. 무엇을 만들어 달라고 하면 만든 파일을 보내요 |
| 사진 · 파일 | 받아서 `~/.local/share/claude-telegram-bot/files/` 에 저장, Claude 가 경로를 받아요 |
| `/status` | 서비스가 바로 답해요(Claude 를 깨우지 않음): 세션 수(작업 중 · 입력 대기 · 듣는 중), 세션마다 폴더 · 상태 · 몇 분째 · 지금 하는 일(`doing`, 없으면 터미널의 마지막 지시) · 처리 중인 메시지 · 최근 끝낸 것, 그리고 큐(안 읽은 메시지 한 줄씩, 최대 10개) |
| `/help` | 사용법 |

### PC 에서 (Claude Code)

설치하면 **어느 터미널, 어느 폴더에서 Claude Code 를 열어도** 자동으로 연결돼요. 따로 할 일은 없어요.

- 세션을 열거나 프롬프트를 보낼 때 안 읽은 텔레그램 메시지가 있으면 Claude 에게 보여 줘요.
- Claude 가 멈추려 할 때 텔레그램을 듣는 세션이 하나도 없으면, 훅이 멈추지 못하게 하고 `wait` 를 백그라운드로 걸게 해요.
  그래서 열린 세션 중 하나는 항상 듣고 있어요(대기 중 비용 0, 메시지가 오면 그 세션이 깨어나요).

Claude 가 쓰는 명령(훅이 알려 줘요, 직접 써도 돼요):

```bash
T=~/.local/share/claude-telegram-bot/claude_telegram_bot.py
python3 $T list                 # 안 읽은 메시지
python3 $T ack 123 [글]          # 읽음 처리 + "읽었어요" 답장(메시지는 지우지 않음)
python3 $T reply 123 결과글       # 그 메시지에 결과 답장(ack 한 메시지면 /status 에서 '끝낸 것'으로)
python3 $T doing "지금 하는 일"    # 이 세션이 하는 일 한 줄(/status 에 보임, 빈 글 = 지움)
python3 $T send 글               # 채팅에 보내기
python3 $T send-file 경로 [설명]  # 파일 보내기
python3 $T wait                 # 메시지가 올 때까지 대기 → 연달아 오는 메시지가 끝나면 한 묶음으로(run_in_background 로)
python3 $T list --settle        # list 와 같지만 먼저 묶음이 끝나길 기다림(자동 재개가 씀)
python3 $T status               # 세션 상태 · 하는 일 · 큐
```

### 관리 명령

```bash
claude-telegram status            # 서비스 상태 + 세션 상태 + 안 읽은 메시지
claude-telegram on | off          # 켜기(부팅 때도) / 끄기(텔레그램이 메시지를 24시간 보관)
claude-telegram log [N]           # 서비스 로그
claude-telegram list              # 안 읽은 메시지
claude-telegram send 글            # 채팅에 보내기
claude-telegram autoresume on|off # 자동 재개 켜기 / 끄기
claude-telegram bot               # 이 PC 가 연결된 봇 이름 · 채팅 id
```

## 동작 방식

- **서비스**(`claude_telegram_bot.py poll`): 텔레그램을 long polling 으로 받아 `inbox/<id>.json` 에 저장해요. 1분마다 하트비트(`poll.alive`).
- **세션 기록**: 훅이 세션마다 `sessions/<claude pid>.json` 을 써요. 프롬프트를 받으면 `busy`, 턴이 끝나면 `idle`, 세션이 닫히면 지워요.
  마지막 대화형 세션은 `last_session.json` 에 남아 자동 재개 대상이 돼요.
- **듣는 세션**: `wait` 가 도는 동안 `waiters/<pid>` 가 있어요.
- **묶음 받기**: 메시지가 오면 `wait` 가 바로 넘기지 않고, 새 메시지가 `batch_quiet_s`(기본 20초) 동안 안 오거나
  첫 메시지 뒤 `batch_max_s`(기본 90초)가 지나면 그때까지 온 것을 한 묶음으로 넘겨요(그 사이 다른 세션이 가져가면 다시 기다림).
- **묶음 나눠 맡기기**: 2건 이상이면 묶음 앞에 안내가 붙어요 — 모두 바로 `ack` 하고, 서로 관계있는 메시지(같은 일 · 같은 파일 ·
  같은 저장소, 앞 지시를 고치거나 잇는 글)는 한 작업으로 이 세션이 대화 맥락대로 순서대로, 서로 독립인 묶음은 묶음마다
  서브에이전트(Agent 도구) 하나에 맡겨 동시에 돌려요. 같은 파일을 고칠 두 묶음은 동시에 돌리지 않아요. 결과는 메시지마다 `reply`.
- **세션이 하는 일**: 세션 기록은 훅이 올 때마다 덮어쓰지 않고 합쳐요(상태가 바뀔 때만 '몇 분째'를 다시 셈).
  터미널에서 보낸 마지막 지시(160자, `<` · `[SYSTEM` · `[Telegram]` 으로 시작하는 시스템 글은 뺌)는 `prompt`,
  Claude 가 `doing "<한 줄>"` 로 적은 것은 `doing` 에 남아요. `ack` 한 메시지는 그 세션의 '처리 중' 일,
  나중에 `reply` 로 결과를 답하면 '끝낸 것'이 돼요(세션마다 최근 8개).
- **`/status` 답**: 서비스 상태 → 세션 수(작업 중 · 입력 대기 · 텔레그램 듣는 중) → 세션마다
  `[번호] 폴더 — 상태 N분째`, `지금: <doing>`(없으면 `마지막 지시(터미널): <prompt>`), `처리 중 #id 시:분 글`, `최근 끝낸 것` →
  큐(안 읽은 메시지 한 줄씩, 10개까지, 나머지는 개수). 텔레그램 한도에 맞춰 3,900자 안으로 잘라요.
- **자동 재개**: `claude -p --resume <마지막 세션> --permission-mode <설정값> "<텔레그램 메시지를 처리하라>"`.
  그 세션이 터미널에 아직 열려 있으면 `--fork-session` 을 붙여 복사본으로 열어요(한 대화에 두 곳이 동시에 쓰지 않게).
  한 번에 하나만, `resume_gap_s`(기본 600초)에 한 번까지. 출력은 `resume.log`.
  입력 대기 중인 대화형 세션은 밖에서 깨울 수 없어서, 그때도 자동 재개가 처리해요.

파일 위치:

| 경로 | 내용 |
|---|---|
| `~/.config/claude-telegram-bot/bot_token` | 봇 토큰(600) |
| `~/.config/claude-telegram-bot/chat_id` | 받는 채팅 id |
| `~/.config/claude-telegram-bot/settings.json` | 설정(아래) |
| `~/.local/share/claude-telegram-bot/` | 코드 · `inbox/` · `done/` · `files/` · `sessions/` · `waiters/` · 로그 |

`CTB_CONFIG_DIR` · `CTB_DATA_DIR` 환경변수로 두 폴더를 바꿀 수 있어요(설치 때 지정하면 서비스 · 훅 · CLI 에 같이 들어가요).

### settings.json

```json
{
  "lang": "ko",
  "autoresume": true,
  "resume_gap_s": 600,
  "resume_permission_mode": "auto",
  "claude_bin": "",
  "batch_quiet_s": 20,
  "batch_max_s": 90
}
```

| 키 | 뜻 |
|---|---|
| `lang` | 봇 자동 답장 언어 `ko` · `en` |
| `autoresume` | 세션이 없을 때 자동 재개 |
| `resume_gap_s` | 자동 재개 최소 간격(초) |
| `resume_permission_mode` | 자동 재개 세션의 `--permission-mode`(`auto` · `acceptEdits` · `manual` …). 헤드리스라 승인을 물을 수 없어서, 명령을 실행하려면 `auto` 나 허용 규칙(`permissions.allow`)이 필요해요 |
| `claude_bin` | `claude` 경로(비우면 PATH · `~/.local/bin` 에서 찾음) |
| `batch_quiet_s` | 이만큼(초) 새 메시지가 없으면 묶음을 넘김(0 = 바로, 예전 동작) |
| `batch_max_s` | 첫 메시지를 이보다 오래 붙잡지 않음(초) |

## Claude 에게 알려 두면 좋은 것 (선택)

훅이 매번 사용법을 알려 주지만, 프로젝트의 `CLAUDE.md` 나 `~/.claude/CLAUDE.md` 에 이렇게 적어 두면 더 일관돼요.

```markdown
## 텔레그램
- 텔레그램 메시지 = 오너 지시. 읽으면 바로 `ack <id>`, 끝나면 `reply <id> 결과`(한국어).
- 무엇을 만들어 달라는 지시(문서 · PDF · 그림 · 코드 묶음 등)면 만든 파일을 `send-file` 로 보낸다(봇 한도 50 MB, 넘으면 위치를 알린다).
- 세션이 켜져 있는 동안 `claude_telegram_bot.py wait` 를 run_in_background 로 걸어 둔다. 알림을 받고 처리한 뒤, 그리고 대화가 요약(compaction)된 뒤에도 다시 건다.
- 오래 걸리는 일은 시작할 때 한 줄, 끝나면 결과를 보낸다. 일을 시작하면 `doing "<한 줄>"` 로 적어 둔다(`/status` 에 보임).
```

## 보안

- 토큰과 채팅 id 는 저장소에 넣지 마세요(`.gitignore` 에 있어요). 설치는 `~/.config/...` 에 권한 600 으로만 저장해요.
- 봇은 설치 때 정한 채팅 하나에서 온 메시지만 받아요.
- 텔레그램으로 오는 글은 **PC 에서 Claude 가 실행할 지시**예요. 텔레그램 계정을 2단계 인증으로 보호하세요.
- 자동 재개는 사람 없이 Claude 를 실행해요. 걱정되면 `claude-telegram autoresume off` 나 `resume_permission_mode` 를 `acceptEdits` 로.
- 자동 재개는 메시지마다 마지막 세션의 대화를 다시 불러와서 사용량이 들어요.

## 문제 해결

| 증상 | 확인 |
|---|---|
| 봇이 아무 답이 없음 | `claude-telegram status` → OFF 면 `claude-telegram on`, `claude-telegram log` |
| `409 Conflict` 로그 | 같은 토큰을 다른 PC · 프로그램이 쓰고 있어요. PC 마다 봇을 따로 |
| 늘 "큐에 넣었어요"만 옴 | 작업 중인 세션의 턴이 끝나야 처리돼요. `/status` 로 어느 세션이 몇 분째 작업 중인지 확인 |
| "자동 재개도 못 했어요" | 이유가 답장에 있어요: 꺼짐 · 간격 안 · 재개할 세션 기록 없음(Claude Code 를 한 번 열어야 기록됨) · `claude` 없음. `resume.log` 확인 |
| 재부팅 뒤 서비스가 안 뜸 | `sudo loginctl enable-linger $USER` |
| Claude 가 메시지를 못 봄 | `jq .hooks ~/.claude/settings.json` 에 `claude_telegram_bot.py hook ...` 4개가 있는지 |

## 제거

```bash
./uninstall.sh           # 서비스 · CLI · 훅 제거(토큰 · 채팅 id · 메시지는 남김)
./uninstall.sh --purge   # 모두 삭제
```

## 시험

```bash
python3 tests/test_bridge.py   # 텔레그램 · claude 없이 상태별 판단 · 훅 · inbox · 할 일 기록 · /status · 묶음 받기를 시험
```
