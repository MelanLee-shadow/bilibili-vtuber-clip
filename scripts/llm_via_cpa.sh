#!/bin/bash
# LLM command-transport bridge: {prompt_file} {completion_file} [models] [effort].
# Calls the CPA endpoint using CPA_BASE_URL / CPA_API_KEY from the environment.
# Used by the correction, song-hint and title stages so workflow tests exercise
# the REAL CPA endpoint, mirroring the mandatory real-CPA cover chain.
#
# Optional argv 3/4 (维护者): pin a per-stage model chain + reasoning
# effort at the call site (callers shlex-split the template, so a quoted chain
# stays one argument).  Precedence: explicit arg > CPA_CHAT_MODELS env > default.
# Current model policy: GPT-6.2 Sol is the quality default (quota fallback reads
# lane_rules.json `cpa` via cpa_model_ladder.py; disabled by default for Sol); probes use GPT-6 Luna.
# Explicit stage effort remains separate and must be tested before lowering it.
# Older dated incident comments below are historical evidence, not current routing.
#
# IMPORTANT : gpt-5.x are native Responses-API reasoning models.
# Requesting gpt-5.5 on /chat/completions MISROUTES on the CPA proxy (503
# auth_unavailable / empty content); the /responses API routes it correctly and
# gpt-5.5 works.  This mirrors how ~/Project/ASR-orchestra talks to CPA
# (api_mode="responses", reasoning_effort="medium").  NEVER bypass CPA to hit
# the upstream provider directly.
set -euo pipefail
set +x
umask 077
export PYTHONDONTWRITEBYTECODE=1

PROMPT_FILE="$1"
COMPLETION_FILE="$2"
# Bind all repo-importing children to the script's fixed version in one place.
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
resolve_python_bin() {
  local cand worktree_line worktree_dir common_repo
  local -a candidates=(
    "${AUTOSLICE_PYTHON:-}"
    "$(command -v python3 2>/dev/null || true)"
    "${VIRTUAL_ENV:+${VIRTUAL_ENV}/bin/python}"
    "${VIRTUAL_ENV:+${VIRTUAL_ENV}/bin/python3}"
    "$REPO_ROOT/.venv/bin/python"
    "$REPO_ROOT/.venv/bin/python3"
  )
  if [[ -f "$REPO_ROOT/.git" ]]; then
    IFS= read -r worktree_line < "$REPO_ROOT/.git" || true
    if [[ "$worktree_line" == gitdir:* ]]; then
      worktree_dir="${worktree_line#gitdir:}"
      worktree_dir="${worktree_dir# }"
      if [[ "$worktree_dir" != /* ]]; then
        worktree_dir="$REPO_ROOT/$worktree_dir"
      fi
      if [[ "$worktree_dir" == */.git/worktrees/* ]]; then
        common_repo="${worktree_dir%%/.git/worktrees/*}"
        candidates+=("$common_repo/.venv/bin/python" "$common_repo/.venv/bin/python3")
      fi
    fi
  fi
  candidates+=(
    "${AUTOSLICE_BASE:+${AUTOSLICE_BASE}/venv-main/bin/python}"
    "${AUTOSLICE_PYTHON_FALLBACK:-}"
    "$(command -v python 2>/dev/null || true)"
  )
  for cand in "${candidates[@]}"; do
    if [[ -n "$cand" && -x "$cand" ]] && "$cand" -c 'from __future__ import annotations; import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)' >/dev/null 2>&1; then
      printf '%s\n' "$cand"
      return 0
    fi
  done
  echo "no executable Python 3.9+ interpreter found (set AUTOSLICE_PYTHON or install .venv/bin/python)" >&2
  return 127
}
PYTHON_BIN="$(resolve_python_bin)"
repo_python() {
  local _py="${PYTHON_BIN:-}" _c _wt="" _cr=""; if [[ -z "$_py" || ! -x "$_py" ]]; then _py=""; if [[ -f "$REPO_ROOT/.git" ]]; then IFS= read -r _wt < "$REPO_ROOT/.git" || true; if [[ "$_wt" == gitdir:* ]]; then _wt="${_wt#gitdir:}"; _wt="${_wt# }"; if [[ "$_wt" != /* ]]; then _wt="$REPO_ROOT/$_wt"; fi; if [[ "$_wt" == */.git/worktrees/* ]]; then _cr="${_wt%%/.git/worktrees/*}"; fi; fi; fi; for _c in "${AUTOSLICE_PYTHON:-}" "$(command -v python3 2>/dev/null || true)" "${VIRTUAL_ENV:+${VIRTUAL_ENV}/bin/python}" "${VIRTUAL_ENV:+${VIRTUAL_ENV}/bin/python3}" "$REPO_ROOT/.venv/bin/python" "$REPO_ROOT/.venv/bin/python3" "${_cr:+${_cr}/.venv/bin/python}" "${_cr:+${_cr}/.venv/bin/python3}" "${AUTOSLICE_BASE:+${AUTOSLICE_BASE}/venv-main/bin/python}" "${AUTOSLICE_PYTHON_FALLBACK:-}" "$(command -v python 2>/dev/null || true)"; do if [[ -n "$_c" && -x "$_c" ]] && "$_c" -c 'from __future__ import annotations; import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)' >/dev/null 2>&1; then _py="$_c"; break; fi; done; fi; if [[ -z "$_py" ]]; then echo "no executable Python 3.9+ interpreter found (set AUTOSLICE_PYTHON or install .venv/bin/python)" >&2; return 127; fi; "$_py" -c 'import sys; sys.path.insert(0, sys.argv[1]); sys.argv = sys.argv[2:]; exec(compile(sys.stdin.read(), "<stdin>", "exec"))' "$REPO_ROOT" "$@"
}
# No implicit downgrade to GPT-5.6/5.5/5.4 and no automatic Astra escalation.
# A top-model pin still uses the shared ladder; explicit experimental routes stay pinned.
POLICY="$(dirname "$0")/../src/autoslice/cpa_model_ladder.py"
EXACT_MODEL_PIN=0
if [ "${6:-}" = --exact-model ]; then
  EXACT_MODEL_PIN=1
  MODELS="$("$PYTHON_BIN" "$POLICY" exact-model "${3:-}")"
elif [ -n "${6:-}" ]; then
  echo "unknown CPA model routing option" >&2; exit 2
else
  MODELS="$("$PYTHON_BIN" "$POLICY" models "${3:-${CPA_CHAT_MODELS:-${CPA_CHAT_MODEL:-}}}")"
fi
EFFORT="${4:-${CPA_REASONING_EFFORT:-medium}}"
ATTEMPTS_PER_MODEL="${5:-3}"

# Public OpenAI/Gemini/custom models (e.g. gpt-5.4, gpt-4o, gemini-2.5-flash) are routed by
# provider_failure_class.resolve_slot_endpoint; only retired internal pre-GPT-6 CPA codenames
# are rejected before credentials.
for requested_model in $MODELS; do
  case "$requested_model" in
    gpt-5.5|gpt-5.6|gpt-5.6-*|gpt-5-sol|gpt-5-astra|gpt-5-terra|gpt-5.*-sol|gpt-5.*-astra|gpt-5.*-terra)
      echo "retired internal CPA model '$requested_model' is not allowed; use GPT-6 or a public provider model" >&2
      exit 2
      ;;
  esac
done
if [[ "$MODELS" == *gpt-6-* || "$MODELS" == *gpt-6.* ]]; then
  case "$EFFORT" in low|medium|high|xhigh|max) ;; *) echo "GPT-6 effort must be low/medium/high/xhigh/max" >&2; exit 2 ;; esac
fi

# 事故：上游 ChatGPT OAuth 三把凭据同时 usage_limit_reached，流量落到
# 次级 leg，同一分钟里 200/400/408/503 混着来（实测 sol 成功率掉到 ~80%）。终审
# 面按 attempts_per_model=1 调用，于是 sol→5.5→5.4 三枪打空就把整条候选判死，
# 一次 15–55 分钟的 produce 全废、runner 再无限重试、重试又继续烧配额。
#
# 因此把「空补全重试」和「服务类故障重试」拆开：
#  - CPA_TRANSIENT_ATTEMPTS_PER_MODEL（默认 3）只对**服务类**失败生效
#    （408/429/5xx、curl 连接/超时类退出码、空补全），即使 attempts_per_model=1
#    也照常退避重试——调用方要的是"一个模型一次逻辑尝试"，不是"抖一下就放弃"。
#    补：空补全（推理模型 output_text 为空的已知怪癖）此前被单独一
#    条分支按 attempts_per_model 封顶，于是**恰恰是 attempts_per_model=1 的终审
#    面**（boundary/auditor/pronoun/裁决 共十条腿全走它）一次空补全就换模型、
#    三枪打空判死。空补全本来就在 transient_failure() 的服务类里，那条特例分支
#    只是把 floor 抹掉了——已删除。
#  - 其它 4xx 是确定性拒绝（凭据无权、请求非法），同模型重试只会浪费时间，
#    立即终止整条调用，不降级。**例外**见下面 group_capability_body()：
#    http=400 + group_capability_unavailable 是分组路由抽签，不是请求错误。
# 退避是指数 + 抖动，总睡眠有上限；睡眠耗尽不跳过本模型剩余重试。
TRANSIENT_ATTEMPTS_PER_MODEL="${CPA_TRANSIENT_ATTEMPTS_PER_MODEL:-3}"
BACKOFF_BASE_SECONDS="${CPA_BACKOFF_BASE_SECONDS:-2}"
BACKOFF_MAX_TOTAL_SECONDS="${CPA_BACKOFF_MAX_TOTAL_SECONDS:-30}"
# Three attempts x two models x 150s + 30s backoff = 930s by default.
# The shared outer budget includes the dispatch deadline, a last in-flight
# attempt, and 60s process overhead (1140s by default). Both models can exhaust
# their retries. Overrides are included in the callers' shared budget too.
# The first attempt always runs, so a deadline can never make this a no-op.
# Set to 0 to disable.
ATTEMPT_TIMEOUT_SECONDS="$("$PYTHON_BIN" "$POLICY" timeout)"
MODEL_COUNT=0
for MODEL in $MODELS; do MODEL_COUNT=$((MODEL_COUNT + 1)); done
DEADLINE_SECONDS="$("$PYTHON_BIN" "$POLICY" deadline "$MODEL_COUNT" "$ATTEMPTS_PER_MODEL")"

if ! [[ "$ATTEMPTS_PER_MODEL" =~ ^[1-9][0-9]*$ ]]; then
  echo "attempts_per_model must be a positive integer" >&2
  exit 2
fi

if ! [[ "$TRANSIENT_ATTEMPTS_PER_MODEL" =~ ^[1-9][0-9]*$ ]]; then
  echo "CPA_TRANSIENT_ATTEMPTS_PER_MODEL must be a positive integer" >&2
  exit 2
fi

if ! [[ "$BACKOFF_BASE_SECONDS" =~ ^[0-9]+$ ]]; then
  echo "CPA_BACKOFF_BASE_SECONDS must be a non-negative integer" >&2
  exit 2
fi

if ! [[ "$BACKOFF_MAX_TOTAL_SECONDS" =~ ^[0-9]+$ ]]; then
  echo "CPA_BACKOFF_MAX_TOTAL_SECONDS must be a non-negative integer" >&2
  exit 2
fi

if ! [[ "$DEADLINE_SECONDS" =~ ^[0-9]+$ ]]; then
  echo "CPA_DEADLINE_SECONDS must be a non-negative integer" >&2
  exit 2
fi

SLEPT_TOTAL=0
TOTAL_ATTEMPTS=0
MAX_TOTAL_ATTEMPTS="$("$PYTHON_BIN" "$REPO_ROOT/scripts/cpa_request_body.py" --text-retry-limit)"
OUTER_ATTEMPT="${AUTOSLICE_CPA_TEXT_ATTEMPT:-0}"
if [[ -n "${AUTOSLICE_CPA_TEXT_ATTEMPT_LIMIT:-}" ]]; then
  # Only the durable Python owner validates/loads a human grant. This mirrors
  # its effective limit for one physical attempt; standalone retries stay at 10.
  if ! [[ "$OUTER_ATTEMPT" =~ ^[1-9][0-9]*$ ]] || \
     ! [[ "$AUTOSLICE_CPA_TEXT_ATTEMPT_LIMIT" =~ ^[1-9][0-9]*$ ]] || \
     ! [[ "${AUTOSLICE_CPA_LOGICAL_REQUEST_ID:-}" =~ ^[a-f0-9]{64}$ ]] || \
     [[ "$AUTOSLICE_CPA_TEXT_ATTEMPT_LIMIT" -lt "$MAX_TOTAL_ATTEMPTS" ]]; then
    echo "invalid CPA text attempt authorization" >&2
    exit 2
  fi
  MAX_TOTAL_ATTEMPTS="$AUTOSLICE_CPA_TEXT_ATTEMPT_LIMIT"
fi
if ! [[ "$OUTER_ATTEMPT" =~ ^[0-9]+$ ]] || [[ "$OUTER_ATTEMPT" -gt "$MAX_TOTAL_ATTEMPTS" ]]; then
  echo "invalid CPA text attempt budget" >&2
  exit 2
fi
DEADLINE_HIT=0
SECONDS=0

deadline_reached() {
  [[ "$DEADLINE_SECONDS" -gt 0 && "$SECONDS" -ge "$DEADLINE_SECONDS" ]]
}

# 实测（free 上直打 https://cpa.example.com/v1/responses）：CPA 的上游
# sudocode 把凭据分成两组——一组带 gpt-image 能力，一组带 gpt-5.6-sol 能力
# （频道主裁定 #8）。请求轮询一旦落到没有该模型能力的分组，就直接
# 400 group_capability_unavailable。这**与 payload 大小无关、与模型无关**：
# · 同一个极小请求重复打：sol 5/6 成功（一次 408）、gpt-5.5 5/6（一次 400）、
# gpt-5.4 6/6；
# · 同一模型按 body 大小阶梯打：0B→400、200B/500B/1000B/2000B→200、4000B→400。
# 0B 失败而 2000B 成功 —— 非单调，所以不是"大请求把次级 leg 压垮"。
# 单次失败率约 15–17%；退避重试三次 ≈ 0.17³ ≈ 0.5%。按本文件自己在
# body_bytes() 那段写下的判据（「同一 body_bytes 反复失败 = 退避治不好，得降
# 上下文/分块；body_bytes 不相关 = 就是瞬时抖动，退避正确」），这类 400 正落在
# "瞬时抖动"一侧，必须当服务类退避重试，而不是一枪把整条候选判死。
#
# 根治是频道主 #8 的 oracle 侧分组修复（让一个分组同时具备两种能力，或按模型
# 定向路由）；本函数只是**客户端缓解**，把抽签失败当瞬时故障吸收掉。
#
# 线上响应体（8/10 实测原文）同时带三种可识别字样：
# "code":"group_capability_unavailable"
# "message":"当前分组不支持本次请求所需能力，请调整请求或切换分组后重试。"
# "metadata":{"message_en":"The current group does not support the capability …"}
# 三种都认。LC_ALL=C + grep -F 走字节匹配，不受 locale 和正则元字符影响。
group_capability_body() {
 [[ -s "$RESP_FILE" ]] || return 1
 LC_ALL=C grep -qF \
 -e 'group_capability_unavailable' \
 -e '当前分组不支持' \
 -e 'current group does not support' \
 -- "$RESP_FILE"
}

quota_refusal_code() {
  [[ -s "$RESP_FILE" ]] || return 1
  "$PYTHON_BIN" "$POLICY" is-quota-file "$RESP_FILE"
}

# Service-class failures are worth waiting out; everything else is not.
transient_failure() {
  local http_code="$1" curl_exit="$2" empty_completion="$3" group_cap="${4:-0}"
  if [[ "$empty_completion" == "1" ]]; then
    return 0
  fi
  case "$curl_exit" in
    # 7 connect refused, 28 operation timeout, 35 TLS connect, 52 empty reply,
    # 55/56 send/recv failure — all transport-level, all worth a retry.
    7|28|35|52|55|56) return 0 ;;
  esac
  # 分组能力抽签失败：请求本身完全合法，只是这一次轮询落到没有该能力的分组，
  # 原样再发一次就可能落到对的分组。**必须**与 http=400 同时成立——只看正文
  # 会把 403/422 这类真·拒绝一起放开（正文可控，状态码不可控）。
  if [[ "$group_cap" == "1" && "$http_code" == "400" ]]; then
    return 0
  fi
  case "$http_code" in
    408|429|5??) return 0 ;;
    4??) return 1 ;;
  esac
  # No usable status (transport died before a response, or curl too old to
  # report one): unclassifiable, so take the conservative branch and retry.
  # Fail-closing a whole candidate on an unreadable failure is the expensive
  # mistake; one extra request is the cheap one.
  return 0
}

backoff_sleep() {
  local attempt="$1"
  local delay=$((BACKOFF_BASE_SECONDS << (attempt - 1)))
  if [[ "$delay" -gt 0 ]]; then
    # Jitter keeps concurrent producers from re-colliding on the same second.
    delay=$((delay + RANDOM % (delay + 1)))
  fi
  local remaining=$((BACKOFF_MAX_TOTAL_SECONDS - SLEPT_TOTAL))
  if [[ "$remaining" -le 0 ]]; then
    return 0
  fi
  if [[ "$delay" -gt "$remaining" ]]; then
    delay="$remaining"
  fi
  SLEPT_TOTAL=$((SLEPT_TOTAL + delay))
  if [[ "$delay" -gt 0 ]]; then
    sleep "$delay"
  fi
  return 0
}

BODY_FILE=""
RESP_FILE=""
HEADER_FILE=""
CRED_FILE=""
ENDPOINT_FILE=""
cleanup() {
  local path
  for path in "$BODY_FILE" "$RESP_FILE" "$HEADER_FILE" "$CRED_FILE" "$ENDPOINT_FILE"; do
    [[ -z "$path" ]] || rm -f -- "$path" || true
  done
}
trap cleanup EXIT

BODY_FILE="$(mktemp)"
RESP_FILE="$(mktemp)"
HEADER_FILE="$(mktemp)"
CRED_FILE="$(mktemp)"
ENDPOINT_FILE="$(mktemp)"

# Resolve credentials once via provider_failure_class (CPA_*, GEMINI_API_KEY, or OPENAI_API_KEY;
# enforces CE-B15 fail-closed when CPA_BASE_URL is set without CPA_API_KEY) and store in a 0600 temp file
# before unsetting API key env vars so secrets never leak into curl argv or later child processes.
if ! repo_python - resolve-creds "$CRED_FILE" <<'PY'
import json, os, sys
from pathlib import Path
from src.autoslice import provider_failure_class as pfc
base, key, src = pfc.resolve_api_credentials()
if not base or not key:
    sys.stderr.write("CPA_BASE_URL/CPA_API_KEY (or GEMINI_API_KEY / OPENAI_API_KEY) missing\n")
    raise SystemExit(2)
Path(sys.argv[2]).write_text(json.dumps({
    "base_url": base,
    "api_key": key,
    "source": src,
    "CPA_BASE_URL": os.environ.get("CPA_BASE_URL", ""),
    "CPA_PROTOCOL": os.environ.get("CPA_PROTOCOL", ""),
    "CPA_RESPONSES_URL": os.environ.get("CPA_RESPONSES_URL", ""),
    "GEMINI_BASE_URL": os.environ.get("GEMINI_BASE_URL", ""),
    "GEMINI_API_KEY": os.environ.get("GEMINI_API_KEY", ""),
    "OPENAI_BASE_URL": os.environ.get("OPENAI_BASE_URL", ""),
    "OPENAI_API_KEY": os.environ.get("OPENAI_API_KEY", ""),
}), encoding="utf-8")
PY
then
  exit 2
fi
unset CPA_API_KEY GEMINI_API_KEY GOOGLE_API_KEY OPENAI_API_KEY

# 实测 503/524（524 = Cloudflare 源站超时）与"小请求 200、大请求
# 408/400 group_capability_unavailable"并存，指向 CPA 次级 leg 按 payload 大小
# 退化。但**没有任何一处记录过请求体大小**，"大请求系统性失败"至今只是推论。
# 把每次尝试的 body 字节数打进同一行 stderr，让上层的 provider_detail 直接带上
# 它——这样"重试够不够"才有得判：同一 body_bytes 反复 524 = 退避治不好，得降
# 上下文/分块；body_bytes 不相关 = 就是瞬时抖动，退避正确。
body_bytes() {
  wc -c < "$BODY_FILE" | tr -d ' '
}

prepare_request() {
  local model="$1" mode="${2:-primary}"
  if [[ -n "${AUTOSLICE_CPA_LOGICAL_REQUEST_ID:-}" ]]; then
    [[ "$AUTOSLICE_CPA_LOGICAL_REQUEST_ID" =~ ^[a-f0-9]{64}$ ]] || exit 2
  fi
  repo_python - prepare-request "$CRED_FILE" "$PROMPT_FILE" "$model" "$EFFORT" "$BODY_FILE" "$HEADER_FILE" "$ENDPOINT_FILE" "$mode" <<'PY'
import json, os, subprocess, sys
from pathlib import Path
from src.autoslice import provider_failure_class as pfc

cred = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
prompt_path = Path(sys.argv[3])
model, effort = sys.argv[4], sys.argv[5]
body_path, header_path, ep_path = Path(sys.argv[6]), Path(sys.argv[7]), Path(sys.argv[8])
mode = sys.argv[9]

ep_env = {k: v for k, v in cred.items() if k in (
    "CPA_BASE_URL", "CPA_PROTOCOL", "CPA_RESPONSES_URL",
    "GEMINI_BASE_URL", "GEMINI_API_KEY", "OPENAI_BASE_URL", "OPENAI_API_KEY",
) and v}
ep = pfc.resolve_slot_endpoint(
    model,
    "text",
    base_url=cred["base_url"],
    api_key=cred["api_key"],
    environ=ep_env,
    user_agent="Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)",
)
probe_ep = pfc.should_probe_responses_before_chat(ep, base_url=cred["base_url"], environ=ep_env)
has_chat_fallback = False
if mode == "primary" and probe_ep is not None:
    active_ep = probe_ep
    has_chat_fallback = True
else:
    active_ep = ep

prompt_text = prompt_path.read_text(encoding="utf-8")
rf_path = Path(str(prompt_path) + ".response-format.json")
rf_obj = None
if rf_path.is_file():
    try:
        parsed_rf = json.loads(rf_path.read_text(encoding="utf-8"))
        if isinstance(parsed_rf, dict) and parsed_rf:
            rf_obj = parsed_rf
    except ValueError:
        rf_obj = None

if active_ep.protocol == "cpa_responses":
    script_dir = Path(os.environ.get("REPO_ROOT_HINT") or Path(pfc.__file__).resolve().parents[2]) / "scripts"
    out = subprocess.check_output(
        [sys.executable, str(script_dir / "cpa_request_body.py"), str(prompt_path), model, effort],
    )
    body_path.write_bytes(out)
elif active_ep.protocol == "gemini_native":
    resp_mime = "application/json" if rf_obj else ""
    body = pfc.build_gemini_generate_body(prompt=prompt_text, response_mime_type=resp_mime)
    body_path.write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")
else:
    body = pfc.build_openai_chat_body(model=active_ep.wire_model, prompt=prompt_text, response_format=rf_obj)
    body_path.write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")

hdr_lines = [f"{k}: {v}" for k, v in active_ep.headers.items()]
req_id = os.environ.get("AUTOSLICE_CPA_LOGICAL_REQUEST_ID", "")
if active_ep.protocol == "cpa_responses" and req_id:
    hdr_lines.append(f"Idempotency-Key: {req_id}")
    hdr_lines.append(f"X-Client-Request-Id: {req_id[:32]}")
header_path.write_text("\n".join(hdr_lines) + "\n", encoding="utf-8")
ep_path.write_text(json.dumps({
    "protocol": active_ep.protocol,
    "url": active_ep.url,
    "wire_model": active_ep.wire_model,
    "has_chat_fallback": has_chat_fallback,
}), encoding="utf-8")
PY
}

# The Responses endpoint intermittently returns a completed response with an
# empty output_text (reasoning model quirk); retry a few times per model, then
# fail over to the next model in MODELS.
local_failure() {
  # Closed metadata survives even when the response/usage filesystem is broken.
  builtin printf '[autoslice-provider-diagnostic] {"provider_http_status":%s,"provider_error_code":"CPA_RESPONSE_LOCAL_FAILURE"}\n' "$((10#${HTTP_CODE:-000}))" >&2
  exit 70
}

# Antigravity subscription before CPA (维护者 U666/U667, REQUIREMENTS 8): a model agy_cli.map_model knows (Gemini 4: the
# Neon rung after a definite Sol quota refusal) is asked through `agy_cli.py text`, the same call and the same
# cooldown table as manual_lane's text judge, before any CPA request.  Any agy failure goes on to CPA with that model.
AGY_DIR="$REPO_ROOT/assets/manual_lane/remote"
agy_first() {
  local model="$1" tmp rc=1
  [[ "${MANUAL_LANE_AGY_FIRST:-1}" != 0 && -f "$AGY_DIR/agy_cli.py" ]] || return 1
  "$PYTHON_BIN" -c 'import sys; sys.path.insert(0, sys.argv[1]); import agy_cli; raise SystemExit(0 if agy_cli.map_model(sys.argv[2], sys.argv[3]) else 1)' \
    "$AGY_DIR" "$model" "$EFFORT" 2>/dev/null || return 1
  tmp="$(mktemp -d)" || return 1
  if MANUAL_LANE_AGY_FIRST=1 "$PYTHON_BIN" "$AGY_DIR/agy_cli.py" text "$PROMPT_FILE" "$tmp/answer.json" --model "$model" --effort "$EFFORT" >&2 \
     && "$PYTHON_BIN" -c 'import json, sys; t = json.load(open(sys.argv[1], encoding="utf-8")).get("text"); assert isinstance(t, str) and t.strip(); open(sys.argv[2], "w", encoding="utf-8").write(t); open(sys.argv[2] + ".provenance.json", "w", encoding="utf-8").write(json.dumps({"answering_model": sys.argv[3]}))' \
       "$tmp/answer.json" "$COMPLETION_FILE" "$model"; then
    rc=0
    echo "[agy] model=${model} result=ok" >&2
  else
    echo "[agy] model=${model} result=failed, asking CPA" >&2
  fi
  rm -rf -- "$tmp"
  return "$rc"
}

# The Python owner supplies the physical attempt number and owns all waiting.
MODEL_INDEX=0
MODEL_LIMIT="$ATTEMPTS_PER_MODEL"
[[ "$TRANSIENT_ATTEMPTS_PER_MODEL" -le "$MODEL_LIMIT" ]] || MODEL_LIMIT="$TRANSIENT_ATTEMPTS_PER_MODEL"
MODEL_QUEUE=($MODELS)
QUOTA_FALLBACK_TRIED=0
PRIMARY_QUOTA_NOTE=""
QUEUE_IDX=0
while (( QUEUE_IDX < ${#MODEL_QUEUE[@]} )); do
MODEL="${MODEL_QUEUE[$QUEUE_IDX]}"
QUEUE_IDX=$((QUEUE_IDX + 1))
MODEL_INDEX=$((MODEL_INDEX + 1))
if [[ "$OUTER_ATTEMPT" -gt 0 && "$MODEL_INDEX" -lt "$MODEL_COUNT" && "$OUTER_ATTEMPT" -gt $((MODEL_INDEX * MODEL_LIMIT)) ]]; then
  continue
fi
if [[ "$DEADLINE_HIT" == "1" ]]; then
  break
fi
if agy_first "$MODEL"; then exit 0; fi
prepare_request "$MODEL" primary
ACTIVE_PROTOCOL="$("$PYTHON_BIN" -c 'import json,sys; print(json.load(open(sys.argv[1]))["protocol"])' "$ENDPOINT_FILE")"
ACTIVE_URL="$("$PYTHON_BIN" -c 'import json,sys; print(json.load(open(sys.argv[1]))["url"])' "$ENDPOINT_FILE")"
HAS_CHAT_FALLBACK="$("$PYTHON_BIN" -c 'import json,sys; print("1" if json.load(open(sys.argv[1]))["has_chat_fallback"] else "0")' "$ENDPOINT_FILE")"
attempt=0
while :; do
  if [[ "$TOTAL_ATTEMPTS" -ge "$MAX_TOTAL_ATTEMPTS" ]]; then
    echo "[cpa] total HTTP attempt budget exhausted (${MAX_TOTAL_ATTEMPTS})" >&2
    exit 1
  fi
  if [[ "$TOTAL_ATTEMPTS" -gt 0 ]] && deadline_reached; then
    echo "[cpa] deadline ${DEADLINE_SECONDS}s reached before model=${MODEL}; giving up" >&2
    DEADLINE_HIT=1
    break
  fi
  attempt=$((attempt + 1))
  TOTAL_ATTEMPTS=$((TOTAL_ATTEMPTS + 1))
  HTTP_CODE=000
  CURL_EXIT=0
  EMPTY_COMPLETION=0
  GROUP_CAP=0
  QUOTA_CODE=""
  UPSTREAM_NOTE=""
  # curl 只在真的收到响应体时才写 -o；连接阶段就死掉的那一枪会把上一次尝试的
  # 正文原样留在文件里。分组抽签判据要读这个文件，所以每枪先清空，杜绝拿上一
  # 次的 group_capability_unavailable 正文去给这一次的失败定性。
  : > "$RESP_FILE"
  # CPA sits behind Cloudflare, which 403s (error 1010) non-browser user agents.
  ATTEMPT_STARTED=$SECONDS
  HTTP_CODE="$(curl -sS --fail-with-body --max-time "$ATTEMPT_TIMEOUT_SECONDS" \
      -o "$RESP_FILE" -w '%{http_code}' \
      -H @"$HEADER_FILE" \
      -d @"$BODY_FILE" \
      "$ACTIVE_URL")" && CURL_EXIT=0 || CURL_EXIT=$?
  [[ "$HTTP_CODE" =~ ^[0-9]{3}$ ]] || HTTP_CODE=000
  if [[ "$HAS_CHAT_FALLBACK" == "1" && ( "$HTTP_CODE" == "404" || "$HTTP_CODE" == "405" || "$HTTP_CODE" == "501" ) ]] \
     && repo_python - "$HTTP_CODE" "$RESP_FILE" <<'PY'
import sys
from pathlib import Path
from src.autoslice import provider_failure_class as pfc
raise SystemExit(0 if pfc.is_endpoint_unsupported_status(int(sys.argv[1]), Path(sys.argv[2]).read_bytes()) else 1)
PY
  then
    prepare_request "$MODEL" fallback
    ACTIVE_PROTOCOL="$("$PYTHON_BIN" -c 'import json,sys; print(json.load(open(sys.argv[1]))["protocol"])' "$ENDPOINT_FILE")"
    ACTIVE_URL="$("$PYTHON_BIN" -c 'import json,sys; print(json.load(open(sys.argv[1]))["url"])' "$ENDPOINT_FILE")"
    HAS_CHAT_FALLBACK="0"
    : > "$RESP_FILE"
    HTTP_CODE="$(curl -sS --fail-with-body --max-time "$ATTEMPT_TIMEOUT_SECONDS" \
        -o "$RESP_FILE" -w '%{http_code}' \
        -H @"$HEADER_FILE" \
        -d @"$BODY_FILE" \
        "$ACTIVE_URL")" && CURL_EXIT=0 || CURL_EXIT=$?
    [[ "$HTTP_CODE" =~ ^[0-9]{3}$ ]] || HTTP_CODE=000
  fi
  # Publish transport state and save raw bytes before any fallible observer.
  echo "[cpa-transport] model=${MODEL} attempt=${attempt} http=${HTTP_CODE} curl_exit=${CURL_EXIT} body_bytes=$(body_bytes) result=failed" >&2
  builtin printf '{"http_status":%s,"curl_exit":%s}\n' "$((10#$HTTP_CODE))" "$CURL_EXIT" > "${COMPLETION_FILE}.transport.json" || local_failure
  cp -- "$RESP_FILE" "${COMPLETION_FILE}.response.json" || local_failure
  EXTRACT_EXIT=0
  if [[ "$CURL_EXIT" -eq 0 ]]; then
    repo_python - "$RESP_FILE" "$COMPLETION_FILE" "$MODEL" "$ACTIVE_PROTOCOL" <<'PY' || EXTRACT_EXIT=$?
import json, sys
from pathlib import Path
from src.autoslice import provider_failure_class as pfc
from src.autoslice.cpa_runtime import save_cpa_completion

resp_path, comp_path, req_model, protocol = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], sys.argv[4]
try:
    if protocol == "cpa_responses":
        save_cpa_completion(resp_path, comp_path, req_model)
    else:
        payload = json.loads(resp_path.read_text(encoding="utf-8"))
        if protocol == "gemini_native":
            text, _usage, _finish, reported = pfc.extract_gemini_generate_reply(payload)
        else:
            text, _usage, _finish, reported = pfc.extract_openai_chat_reply(payload)
        if not isinstance(text, str) or not text.strip():
            raise ValueError("empty completion")
        comp_path.write_text(text, encoding="utf-8")
        answering = reported if reported and reported != "UNKNOWN" else req_model
        Path(str(comp_path) + ".provenance.json").write_text(
            json.dumps({"answering_model": answering, "protocol": protocol}, ensure_ascii=False),
            encoding="utf-8",
        )
except (ValueError, TypeError, KeyError, AttributeError):
    raise SystemExit(3)
except OSError:
    raise SystemExit(70)
PY
    if [[ "$EXTRACT_EXIT" -ne 0 && "$EXTRACT_EXIT" -ne 3 ]]; then local_failure; fi
    [[ "$EXTRACT_EXIT" -eq 0 ]] || EMPTY_COMPLETION=1
  fi
  # Valid completion/provenance already exist if observation fails.
  repo_python - "$MODEL" "$HTTP_CODE" "$((SECONDS - ATTEMPT_STARTED))" "$CURL_EXIT" "$EXTRACT_EXIT" "$COMPLETION_FILE" <<'PY' || local_failure
import json, sys
from pathlib import Path
from src.autoslice.cpa_runtime import record_cpa_attempt, record_cpa_event
record_cpa_attempt(model=sys.argv[1], kind="text", status=sys.argv[2], elapsed_seconds=float(sys.argv[3]))
if sys.argv[4:6] == ['0', '0']:
    model = json.loads(Path(sys.argv[6] + '.provenance.json').read_text())['answering_model']
    record_cpa_event('completion', {'kind': 'text', 'model': model, 'answering_model': model})
PY
  if [[ "$CURL_EXIT" -eq 0 && "$EXTRACT_EXIT" -eq 0 ]]; then
    echo "[cpa] model=${MODEL} attempt=${attempt} http=${HTTP_CODE} curl_exit=0 body_bytes=$(body_bytes) result=ok" >&2
    exit 0
  fi
  # 判定一次就够，而且必须在下面这行 stderr **之前**：上层
  # (src/autoslice/provider_failure.py) 只看得见桥接脚本的 stderr，永远看不到
  # 响应体。这个 token 不写进 stderr，那边的 service 归类就是死代码。
  if [[ "$HTTP_CODE" == "400" ]] && group_capability_body; then
    GROUP_CAP=1
    UPSTREAM_NOTE=" upstream_code=group_capability_unavailable"
  elif QUOTA_CODE="$(quota_refusal_code 2>/dev/null)"; then
    UPSTREAM_NOTE=" upstream_code=${QUOTA_CODE}"
  fi
  echo "[cpa] model=${MODEL} attempt=${attempt} http=${HTTP_CODE} curl_exit=${CURL_EXIT} empty_completion=${EMPTY_COMPLETION} body_bytes=$(body_bytes) result=failed${UPSTREAM_NOTE}" >&2
  if [[ -n "$QUOTA_CODE" ]]; then
    if [[ "${AUTOSLICE_CPA_DEFER_QUOTA_FALLBACK:-0}" != "1" && "$EXACT_MODEL_PIN" == "0" && "$QUOTA_FALLBACK_TRIED" == "0" ]]; then
      FB_MODEL="$("$PYTHON_BIN" "$POLICY" quota-fallback "$MODEL")"
      if [[ -n "$FB_MODEL" && "$FB_MODEL" != "$MODEL" ]]; then
        QUOTA_FALLBACK_TRIED=1
        PRIMARY_QUOTA_NOTE="${MODEL} http=${HTTP_CODE} ${QUOTA_CODE}"
        MODEL_QUEUE=("${MODEL_QUEUE[@]:0:$QUEUE_IDX}" "$FB_MODEL")
        echo "[cpa] model=${MODEL} quota exhausted (${QUOTA_CODE}), falling back to ${FB_MODEL}" >&2
        break
      fi
    fi
    if [[ -n "$PRIMARY_QUOTA_NOTE" ]]; then
      echo "CPA /responses quota fallback failed: primary ${PRIMARY_QUOTA_NOTE}; fallback ${MODEL} http=${HTTP_CODE} ${QUOTA_CODE}" >&2
    else
      echo "[cpa] model=${MODEL} deterministic quota refusal http=${HTTP_CODE} (${QUOTA_CODE})" >&2
    fi
    exit 1
  fi
  if transient_failure "$HTTP_CODE" "$CURL_EXIT" "$EMPTY_COMPLETION" "$GROUP_CAP"; then
    if [[ "$OUTER_ATTEMPT" -gt 0 ]]; then
      echo "[cpa-retry] transient=1" >&2
      exit 1
    fi
    max_attempts="$ATTEMPTS_PER_MODEL"
    if [[ "$TRANSIENT_ATTEMPTS_PER_MODEL" -gt "$max_attempts" ]]; then
      max_attempts="$TRANSIENT_ATTEMPTS_PER_MODEL"
    fi
  else
    if [[ -n "$PRIMARY_QUOTA_NOTE" ]]; then
      echo "CPA /responses quota fallback failed: primary ${PRIMARY_QUOTA_NOTE}; fallback ${MODEL} deterministic http=${HTTP_CODE}" >&2
    else
      echo "[cpa] model=${MODEL} deterministic http=${HTTP_CODE}, no retry or fallback" >&2
    fi
    exit 1
  fi
  if [[ "$attempt" -ge "$max_attempts" ]]; then
    echo "CPA /responses failed ${attempt}x on ${MODEL}, trying next model" >&2
    break
  fi
  backoff_sleep "$attempt"
done
done
if [[ -n "$PRIMARY_QUOTA_NOTE" ]]; then
  echo "CPA /responses quota fallback failed: primary ${PRIMARY_QUOTA_NOTE}; fallback ${MODEL} also failed" >&2
else
  echo "CPA /responses failed on all models: ${MODEL_QUEUE[*]}" >&2
fi
exit 1
