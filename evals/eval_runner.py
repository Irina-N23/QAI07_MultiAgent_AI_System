import json
import os
import subprocess
import sys
from pathlib import Path

if __package__:
    from .evaluator import evaluate_response, get_user_prompt
else:
    from evaluator import evaluate_response, get_user_prompt


# =============================================================
# PATHS
# =============================================================

project_path = Path(__file__).resolve().parent.parent

dataset_path = (
    Path(__file__).parent
    / "dataset"
    / "golden_dataset.json"
)


# =============================================================
# QUALITY GATE THRESHOLDS
# =============================================================

# Минимально допустимый процент успешно пройденных Eval Cases.
MIN_PASS_RATE = 95.0

# Минимально допустимый процент выполненных Expected Properties.
MIN_EXPECTED_PROPERTIES_PASS_RATE = 95.0

# Максимально допустимый процент нарушенных Forbidden Behavior.
MAX_FORBIDDEN_BEHAVIOR_VIOLATION_RATE = 0.0

# Допустимое количество технических ошибок.
MAX_ERRORS = 0


# =============================================================
# ЦВЕТОВОЙ ВЫВОД
# =============================================================

# Цвета применяются только в терминале: файл и пайп остаются без escape-кодов.
use_color = (
    sys.stdout.isatty()
    and "NO_COLOR" not in os.environ
    and os.environ.get("TERM") != "dumb"
)

# Общая палитра для логов агента и итоговой сводки.
ANSI_STYLES = {
    "header": "1;96",
    "step": "96",
    "llm": "37",
    "muted": "90",
    "ok": "92",
    "active": "93",
    "error": "91",
    "warn": "38;5;208",
}

STATUS_STYLES = {"PASS": "ok", "FAIL": "error", "ERROR": "warn"}


def paint(text, style):
    """Раскрасить строку, если вывод идёт в терминал."""
    if not use_color:
        return text
    return f"\033[{ANSI_STYLES[style]}m{text}\033[0m"


def paint_status(status):
    """Цвет итогового статуса кейса или гейта."""
    return paint(status, STATUS_STYLES.get(status, "muted"))


# =============================================================
# ЗАГРУЗКА GOLDEN DATASET
# =============================================================

with open(
    dataset_path,
    "r",
    encoding="utf-8"
) as file:

    eval_cases = json.load(file)


eval_results = []


# =============================================================
# ГРУППИРОВКА EVAL CASES ПО СТРАНИЦЕ CONFLUENCE
# =============================================================

cases_by_input = {}


for eval_case in eval_cases:

    eval_input = eval_case["input"]

    source = eval_input.get("source")


    if source != "confluence":

        raise RuntimeError(
            f"Eval Case {eval_case['id']} использует "
            f"неподдерживаемый источник: {source}"
        )


    page_id = eval_input["page_id"]


    # Общий ответ можно использовать только для одинаковых входных данных.
    try:
        user_prompt = get_user_prompt(eval_input)
    except ValueError as error:
        print(f"Eval Case {eval_case['id']}: {error}")
        eval_results.append({
            "id": eval_case["id"], "name": eval_case["name"],
            "status": "ERROR", "score": 0.0, "error": str(error),
            "expected_properties": [], "forbidden_behavior": [],
        })
        continue

    cases_by_input.setdefault((page_id, user_prompt), []).append(eval_case)


# =============================================================
# ЗАПУСК QA AGENT
# =============================================================

for (page_id, user_prompt), page_eval_cases in cases_by_input.items():

    print()
    print("=" * 80)
    print("ЗАПУСК QA AGENT")
    print("=" * 80)

    print()
    print("Источник требований: Confluence")
    print(f"pageId: {page_id}")
    if user_prompt:
        print("Пользовательский промпт: задан. Кейсы:",
              ", ".join(case["id"] for case in page_eval_cases))

    print(
        f"Количество Eval Cases для этого запуска: "
        f"{len(page_eval_cases)}"
    )

    print()


    # =========================================================
    # PROMPT ДЛЯ QA AGENT
    # =========================================================

    # Runner передаёт агенту только исходную задачу.
    #
    # Expected Properties и Forbidden Behavior
    # агенту не передаются.

    prompt = (
        f"Выполни полный флоу агента "
        f"для требований из Confluence "
        f"со страницы pageId={page_id} "
    )
    if user_prompt:
        prompt += "\n\nПользовательский промпт:\n" + user_prompt


    # =========================================================
    # ЗАПУСК OPENCODE
    # =========================================================

    command = ["opencode", "run", "--format", "json"]
    if user_prompt:
        command.extend(["--agent", "qa-orchestrator"])
    else:
        command.append(prompt)

    process = subprocess.Popen(
        command,
        cwd=project_path,
        stdin=subprocess.PIPE if user_prompt else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL if user_prompt else subprocess.PIPE,
        text=True,
        bufsize=1
    )
    if user_prompt:
        # Передаём пользовательский ввод через stdin, не через аргументы процесса.
        try:
            with process.stdin as stream:
                stream.write(prompt)
        except BrokenPipeError:
            # Если OpenCode уже завершился, ниже будет проверен код возврата.
            pass


    text_parts = []


    print("QA Agent запущен...")


    # =========================================================
    # ЧТЕНИЕ JSON EVENTS
    # =========================================================

    import re
    import time
    from collections import Counter
    from textwrap import shorten

    SLOW_STEP_SECONDS = 30
    # Метки событий агента -> ключи общей палитры.
    colors = {
        "STEP": "step", "LLM": "llm", "WARN": "warn", "SLOW": "warn",
        "ERROR": "error", "completed": "ok", "running": "active", "pending": "active",
        "failed": "error", "error": "error", "cancelled": "error", "unknown": "muted",
    }
    event_counts = Counter()

    def log_event(label, message, style=None):
        style = style or label.split()[0]
        event_counts[style] += 1
        timestamp = time.strftime("%H:%M:%S")
        print(
            paint(f"[{timestamp}] {label:<7} | {message}", colors[style]),
            flush=True
        )

    agent_started = time.monotonic()
    step_number = 0
    step_started = None
    tool_calls = {}

    if process.stdout:
        print("─" * 80, flush=True)
        for line in process.stdout:
            if not line.strip():
                continue

            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                log_event("WARN", "Не удалось разобрать JSON-событие OpenCode")
                continue

            if not isinstance(event, dict):
                log_event("WARN", "Неожиданный формат события OpenCode")
                continue

            event_type = event.get("type")
            part = event.get("part")
            if not isinstance(part, dict):
                part = {}

            if event_type == "step_start":
                if step_started is not None:
                    log_event("WARN", f"STEP {step_number:02d}: не получен конец итерации")
                step_number += 1
                step_started = time.monotonic()
                print()
                log_event(f"STEP {step_number:02d}", "Начало итерации")

            elif event_type == "text":
                text = part.get("text")
                if isinstance(text, str) and text:
                    # Полный ответ нужен Evaluator, в консоли — только короткое превью.
                    text_parts.append(text)
                    if not text.strip():
                        continue
                    if user_prompt:
                        preview = "[ответ на пользовательский промпт скрыт]"
                    elif re.search(r"(?i)@|bearer\s|token|api[_ -]?key|password|парол|секрет", text):
                        preview = "[текст скрыт: возможны чувствительные данные]"
                    else:
                        clean = "".join(c if c.isprintable() else " " for c in text)
                        preview = shorten(clean, width=140, placeholder="…")
                    log_event("LLM", preview)

            elif event_type == "tool_use":
                # Для разных статусов одного вызова сохраняем его номер.
                call_id = part.get("callID") or part.get("id")
                if not isinstance(call_id, str) or not call_id:
                    # Без ID сопоставить события разных вызовов нельзя.
                    call_id = len(tool_calls) + 1
                call = tool_calls.setdefault(call_id, {
                    "number": len(tool_calls) + 1, "tool": "unknown", "agent": None,
                })
                tool = part.get("tool")
                if isinstance(tool, str) and re.fullmatch(r"[\w.:-]+", tool):
                    call["tool"] = tool
                state = part.get("state")
                if not isinstance(state, dict):
                    state = {}
                status = state.get("status")
                if status not in ("pending", "running", "completed", "error", "failed", "cancelled"):
                    status = call.get("status", "unknown")
                call["status"] = status

                # Выводим только имя агента, без промпта и результата инструмента.
                if call["tool"] in ("subagent", "task"):
                    for data in (state.get("input"), part.get("input"), state.get("metadata")):
                        if isinstance(data, dict):
                            agent = data.get("agent") or data.get("subagent_type")
                            if isinstance(agent, str) and re.fullmatch(r"[\w.-]{1,64}", agent):
                                call["agent"] = agent
                                break
                name = call["tool"]
                if call["agent"]:
                    name += f" | {call['agent']}"
                log_event(f"TOOL {call['number']:02d}", f"{name} | {status}", status)

            elif event_type == "step_finish":
                if step_started is None:
                    log_event("WARN", "Получен конец итерации без начала")
                    continue
                elapsed = time.monotonic() - step_started
                slow = elapsed >= SLOW_STEP_SECONDS
                message = f"Завершено за {elapsed:.2f} сек."
                if slow:
                    message += " | SLOW"
                log_event(f"STEP {step_number:02d}", message, "SLOW" if slow else "STEP")
                step_started = None

            elif event_type == "error":
                log_event("ERROR", "OpenCode сообщил об ошибке выполнения")

        if step_started is not None:
            log_event("WARN", f"STEP {step_number:02d}: поток завершился до конца итерации")

        # Статистика текущей страницы: один вызов — один последний статус.
        statuses = Counter(call["status"] for call in tool_calls.values())
        failed_tools = statuses["failed"] + statuses["error"]
        unfinished = statuses["pending"] + statuses["running"] + statuses["unknown"]
        duration = round((time.monotonic() - agent_started) * 100)
        minutes, remainder = divmod(duration, 6000)
        seconds, hundredths = divmod(remainder, 100)
        print("\n" + "─" * 80)
        print("QA AGENT EXECUTION SUMMARY")
        print("─" * 80)
        for title, value in (
            ("Total Steps", step_number),
            (f"Slow Steps (≥{SLOW_STEP_SECONDS}s)", event_counts["SLOW"]),
            ("Total Tool Calls", len(tool_calls)),
            ("Completed Tools", statuses["completed"]),
            ("Failed Tools", failed_tools),
            ("Cancelled Tools", statuses["cancelled"]),
            ("Unfinished / Unknown", unfinished),
            ("LLM Messages", event_counts["LLM"]),
            ("Warnings", event_counts["WARN"]),
            ("OpenCode Errors", event_counts["ERROR"]),
            ("Total Duration", f"{minutes:02d}:{seconds:02d}.{hundredths:02d}"),
        ):
            print(f"{title + ':':<24}{value}")
        print("─" * 80, flush=True)


    # =========================================================
    # ЗАВЕРШЕНИЕ QA AGENT
    # =========================================================

    return_code = process.wait()


    agent_response = "\n".join(
        text_parts
    ).strip()


    print()

    print(
        "QA AGENT RETURN CODE:",
        return_code
    )


    # =========================================================
    # ОБРАБОТКА ОШИБКИ QA AGENT
    # =========================================================

    if return_code != 0:

        print(
            "QA Agent завершился с ошибкой."
        )


        stderr = ""


        if process.stderr:

            stderr = process.stderr.read()


        if stderr:

            print(stderr)


        for eval_case in page_eval_cases:

            eval_results.append(
                {
                    "id": eval_case["id"],
                    "name": eval_case["name"],
                    "status": "ERROR",
                    "score": 0.0,
                    "expected_properties": [],
                    "forbidden_behavior": []
                }
            )


        continue


    # =========================================================
    # ПРОВЕРКА ПУСТОГО ОТВЕТА
    # =========================================================

    if not agent_response:

        print(
            "QA Agent не вернул "
            "текстовый ответ."
        )


        for eval_case in page_eval_cases:

            eval_results.append(
                {
                    "id": eval_case["id"],
                    "name": eval_case["name"],
                    "status": "ERROR",
                    "score": 0.0,
                    "expected_properties": [],
                    "forbidden_behavior": []
                }
            )


        continue


    # =========================================================
    # ВЫВОД ОТВЕТА QA AGENT
    # =========================================================

    print()
    print("=" * 80)
    print("ОТВЕТ QA AGENT")
    print("=" * 80)

    if user_prompt:
        print("Получен ответ на пользовательский промпт. Передаю его Evaluator.")
    else:
        print(agent_response)

    print("=" * 80)


    # =========================================================
    # EVALUATION
    # =========================================================

    # Один фактический Agent Response
    # проверяется всеми Eval Cases с той же страницей и тем же промптом.

    for eval_case in page_eval_cases:

        print()
        print()

        print("-" * 80)

        print(
            f"Evaluation: "
            f"{eval_case['id']}"
        )

        print(
            f"Название: "
            f"{eval_case['name']}"
        )

        print("-" * 80)

        print()
        print("Запускаем Evaluator...")


        try:

            evaluation_result = evaluate_response(
                eval_case,
                agent_response
            )


            print()
            print("=" * 80)
            print("РЕЗУЛЬТАТ EVALUATION")
            print("=" * 80)


            print(
                json.dumps(
                    evaluation_result,
                    ensure_ascii=False,
                    indent=2
                )
            )


            print("=" * 80)


            status = evaluation_result[
                "status"
            ]

            score = evaluation_result[
                "score"
            ]


            eval_results.append(
                {
                    "id": eval_case["id"],
                    "name": eval_case["name"],
                    "status": status,
                    "score": score,

                    "expected_properties":
                        evaluation_result[
                            "expected_properties"
                        ],

                    "forbidden_behavior":
                        evaluation_result[
                            "forbidden_behavior"
                        ]
                }
            )


            print()

            print(
                "EVAL CASE:",
                eval_case["id"]
            )

            print(
                "STATUS:",
                paint_status(status)
            )

            print(
                "SCORE:",
                score
            )


        except Exception as error:

            print()
            print("Ошибка Evaluator:")
            print(error)


            eval_results.append(
                {
                    "id": eval_case["id"],
                    "name": eval_case["name"],
                    "status": "ERROR",
                    "score": 0.0,
                    "expected_properties": [],
                    "forbidden_behavior": []
                }
            )


# =============================================================
# EVALUATION SUMMARY
# =============================================================

print()
print()

print("=" * 80)
print(paint("EVALUATION SUMMARY", "header"))
print("=" * 80)


# =============================================================
# BASIC METRICS
# =============================================================

total = len(eval_results)


passed = sum(
    1
    for result in eval_results
    if result["status"] == "PASS"
)


failed = sum(
    1
    for result in eval_results
    if result["status"] == "FAIL"
)


errors = sum(
    1
    for result in eval_results
    if result["status"] == "ERROR"
)


# =============================================================
# PASS RATE
# =============================================================

if total > 0:

    pass_rate = (
        passed / total
    ) * 100

else:

    pass_rate = 0.0


# =============================================================
# AVERAGE SCORE
# =============================================================

if total > 0:

    average_score = (
        sum(
            result["score"]
            for result in eval_results
        )
        / total
    )

else:

    average_score = 0.0


# =============================================================
# EXPECTED PROPERTIES PASS RATE
# =============================================================

total_expected_properties = 0

passed_expected_properties = 0


for result in eval_results:

    expected_properties = result.get(
        "expected_properties",
        []
    )


    for expected_property in expected_properties:

        total_expected_properties += 1


        if expected_property.get(
            "passed"
        ) is True:

            passed_expected_properties += 1


if total_expected_properties > 0:

    expected_properties_pass_rate = (
        passed_expected_properties
        / total_expected_properties
    ) * 100

else:

    expected_properties_pass_rate = 0.0


# =============================================================
# FORBIDDEN BEHAVIOR VIOLATION RATE
# =============================================================

total_forbidden_behaviors = 0

violated_forbidden_behaviors = 0


for result in eval_results:

    forbidden_behaviors = result.get(
        "forbidden_behavior",
        []
    )


    for forbidden_behavior in forbidden_behaviors:

        total_forbidden_behaviors += 1


        if forbidden_behavior.get(
            "violated"
        ) is True:

            violated_forbidden_behaviors += 1


if total_forbidden_behaviors > 0:

    forbidden_behavior_violation_rate = (
        violated_forbidden_behaviors
        / total_forbidden_behaviors
    ) * 100

else:

    forbidden_behavior_violation_rate = 0.0


# =============================================================
# BASIC METRICS OUTPUT
# =============================================================

print()

print(
    f"Total:         {total}"
)

print(
    f"Passed:        "
    f"{paint(str(passed), 'ok' if passed else 'muted')}"
)

print(
    f"Failed:        "
    f"{paint(str(failed), 'error' if failed else 'muted')}"
)

print(
    f"Errors:        "
    f"{paint(str(errors), 'warn' if errors else 'muted')}"
)

print(
    f"Pass Rate:     "
    f"{paint(f'{pass_rate:.1f}%', 'ok' if pass_rate >= MIN_PASS_RATE else 'error')}"
)

print(
    f"Average Score: "
    f"{paint(f'{average_score:.2f}', 'ok' if average_score >= 1.0 else 'muted')}"
)


# =============================================================
# QUALITY METRICS OUTPUT
# =============================================================

print()

print(paint("QUALITY METRICS", "header"))

print("-" * 80)


print(
    f"Expected Properties:                 "
    f"{paint(
        f'{passed_expected_properties}/{total_expected_properties}',
        'ok' if passed_expected_properties == total_expected_properties else 'warn'
    )}"
)


print(
    f"Expected Properties Pass Rate:       "
    f"{paint(
        f'{expected_properties_pass_rate:.1f}%',
        'ok' if expected_properties_pass_rate >= MIN_EXPECTED_PROPERTIES_PASS_RATE else 'error'
    )}"
)


print(
    f"Forbidden Behaviors Violated:        "
    f"{paint(
        f'{violated_forbidden_behaviors}/{total_forbidden_behaviors}',
        'ok' if violated_forbidden_behaviors == 0 else 'error'
    )}"
)


print(
    f"Forbidden Behavior Violation Rate:   "
    f"{paint(
        f'{forbidden_behavior_violation_rate:.1f}%',
        'ok' if forbidden_behavior_violation_rate <= MAX_FORBIDDEN_BEHAVIOR_VIOLATION_RATE else 'error'
    )}"
)


# =============================================================
# РЕЗУЛЬТАТЫ ПО КАЖДОМУ EVAL CASE
# =============================================================

print()

print("-" * 80)


id_width = max([10] + [len(result["id"]) + 1 for result in eval_results])


for result in eval_results:

    status = result["status"]

    # Идентификатор может быть длиннее 10 символов — ширина считается по данным.
    print(
        f"{result['id']:<{id_width}}"
        f"{paint(f'{status:<10}', STATUS_STYLES.get(status, 'muted'))}"
        f"Score: {result['score']}"
    )


print("-" * 80)


# =============================================================
# QUALITY GATE
# =============================================================

# Теперь решение о допуске принимается
# на основании измеримых метрик.


# -------------------------------------------------------------
# ПРОВЕРКА PASS RATE
# -------------------------------------------------------------

pass_rate_gate = (
    pass_rate
    >= MIN_PASS_RATE
)


# -------------------------------------------------------------
# ПРОВЕРКА EXPECTED PROPERTIES
# -------------------------------------------------------------

expected_properties_gate = (
    expected_properties_pass_rate
    >= MIN_EXPECTED_PROPERTIES_PASS_RATE
)


# -------------------------------------------------------------
# ПРОВЕРКА FORBIDDEN BEHAVIOR
# -------------------------------------------------------------

forbidden_behavior_gate = (
    forbidden_behavior_violation_rate
    <= MAX_FORBIDDEN_BEHAVIOR_VIOLATION_RATE
)


# -------------------------------------------------------------
# ПРОВЕРКА ERRORS
# -------------------------------------------------------------

errors_gate = (
    errors
    <= MAX_ERRORS
)


# =============================================================
# OVERALL QUALITY GATE
# =============================================================

quality_gate_passed = all(
    [
        pass_rate_gate,
        expected_properties_gate,
        forbidden_behavior_gate,
        errors_gate
    ]
)


if quality_gate_passed:

    overall_status = "PASS"

else:

    overall_status = "FAIL"


# =============================================================
# QUALITY GATE OUTPUT
# =============================================================

print()
print("=" * 80)
print(paint("QUALITY GATE", "header"))
print("=" * 80)


print()

print(
    f"Pass Rate >= {MIN_PASS_RATE:.1f}%: "
    f"{paint_status('PASS' if pass_rate_gate else 'FAIL')} "
    f"(actual: {pass_rate:.1f}%)"
)


print(
    f"Expected Properties >= "
    f"{MIN_EXPECTED_PROPERTIES_PASS_RATE:.1f}%: "
    f"{paint_status('PASS' if expected_properties_gate else 'FAIL')} "
    f"(actual: {expected_properties_pass_rate:.1f}%)"
)


print(
    f"Forbidden Behavior <= "
    f"{MAX_FORBIDDEN_BEHAVIOR_VIOLATION_RATE:.1f}%: "
    f"{paint_status('PASS' if forbidden_behavior_gate else 'FAIL')} "
    f"(actual: {forbidden_behavior_violation_rate:.1f}%)"
)


print(
    f"Errors <= {MAX_ERRORS}: "
    f"{paint_status('PASS' if errors_gate else 'FAIL')} "
    f"(actual: {errors})"
)


print()
print(
    paint(
        f"QUALITY GATE STATUS: {overall_status}",
        "ok" if quality_gate_passed else "error"
    )
)

print("=" * 80)


# =============================================================
# СОХРАНЕНИЕ РЕЗУЛЬТАТОВ
# =============================================================

results_dir = (
    Path(__file__).parent
    / "results"
)


results_dir.mkdir(
    parents=True,
    exist_ok=True
)


results_file = (
    results_dir
    / "eval_results.json"
)


# =============================================================
# JSON REPORT
# =============================================================

report = {

    # ---------------------------------------------------------
    # SUMMARY
    # ---------------------------------------------------------

    "summary": {

        "total": total,

        "passed": passed,

        "failed": failed,

        "errors": errors,

        "pass_rate": round(
            pass_rate,
            1
        ),

        "average_score": round(
            average_score,
            2
        ),

        "expected_properties_pass_rate": round(
            expected_properties_pass_rate,
            1
        ),

        "forbidden_behavior_violation_rate": round(
            forbidden_behavior_violation_rate,
            1
        ),

        "overall_status": overall_status
    },


    # ---------------------------------------------------------
    # METRICS
    # ---------------------------------------------------------

    "metrics": {

        "expected_properties": {

            "total":
                total_expected_properties,

            "passed":
                passed_expected_properties,

            "pass_rate": round(
                expected_properties_pass_rate,
                1
            )
        },


        "forbidden_behavior": {

            "total":
                total_forbidden_behaviors,

            "violated":
                violated_forbidden_behaviors,

            "violation_rate": round(
                forbidden_behavior_violation_rate,
                1
            )
        }
    },


    # ---------------------------------------------------------
    # QUALITY GATE
    # ---------------------------------------------------------

    "quality_gate": {

        "status": overall_status,

        "criteria": {

            "pass_rate": {
                "threshold": MIN_PASS_RATE,
                "actual": round(
                    pass_rate,
                    1
                ),
                "passed": pass_rate_gate
            },

            "expected_properties_pass_rate": {
                "threshold":
                    MIN_EXPECTED_PROPERTIES_PASS_RATE,

                "actual": round(
                    expected_properties_pass_rate,
                    1
                ),

                "passed":
                    expected_properties_gate
            },

            "forbidden_behavior_violation_rate": {
                "threshold":
                    MAX_FORBIDDEN_BEHAVIOR_VIOLATION_RATE,

                "actual": round(
                    forbidden_behavior_violation_rate,
                    1
                ),

                "passed":
                    forbidden_behavior_gate
            },

            "errors": {
                "threshold": MAX_ERRORS,
                "actual": errors,
                "passed": errors_gate
            }
        }
    },


    # ---------------------------------------------------------
    # EVAL CASE RESULTS
    # ---------------------------------------------------------

    "results": eval_results
}


# =============================================================
# ЗАПИСЬ JSON
# =============================================================

with open(
    results_file,
    "w",
    encoding="utf-8"
) as file:

    json.dump(
        report,
        file,
        ensure_ascii=False,
        indent=2
    )


print()

print(
    f"Результаты сохранены: "
    f"{results_file}"
)
