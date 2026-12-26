---
name: task-design
description: Создание задач на основании требований
---

## Purpose

Skill `task-design` — навык QA-агента, который на основании проревьюенных требований (`readiness == "ready"`) формирует задачи для разработки в Jira. Скилл не взаимодействует с Jira напрямую: он формирует артефакт-спецификацию задач (`artifacts/<run_id>/jira-tasks.json`), который затем используется агентом для создания задач в Jira через разрешенные операции инструмента Jira.

Skill вызывается subagent-агентом `task-designer` (`.opencode/agents/task-designer.md`). Агентная инструкция задаёт роль и границы агента; skill определяет процедуру и критерии этапа. При конфликте приоритет у skill по процедуре этапа, а агентная инструкция не может ослабить ограничения skill.

Публикация задач в Jira, проверка дубликатов и запись полученных ID — отдельный этап агента (шаги 6–7 агентной инструкции `qa-orchestrator`); скилл в нём не участвует и не заполняет `jira_issue_id` / `jira_issue_key`.

## Inputs

- `artifacts/<run_id>/req-review.json` — результат ревью требований (выход Skill `requirement-review`), валидный по `templates/requirements-review-schema.json`.
- `artifacts/<run_id>/requirements.json` — исходные требования (нужны для цитирования `source_quote` и трассировки), валидный по `templates/requirements-schema.json`.

### Правила обработки входа

- Использовать только требования с `readiness == "ready"`. Требования с `needs_clarification` и `blocked` в задачи не попадают (они уходят в отчет как «не покрытые»).
- Если входной файл ревью отсутствует, невалиден по схеме или `schema_version` не поддерживается — зафиксировать и эскалировать по разделу «Escalation Rules» агентной инструкции. Не восстанавливать данные предположениями.
- Если после фильтрации по `readiness == "ready"` не осталось ни одного требования — зафиксировать «нет требований, готовых к проектированию задач» и эскалировать, не формировать пустой артефакт.
- Скилл не изменяет содержимое файлов `artifacts/<run_id>/req-review.json` и `artifacts/<run_id>/requirements.json`.
- Скилл не взаимодействует с Confluence, Jira и Qase.
- `run_id` и директорию запуска определяет агент на шаге 0; скилл не создаёт директорию, не выбирает и не меняет `run_id`.
- Скилл пишет ровно один артефакт — `artifacts/<run_id>/jira-tasks.json` — сразу после завершения проектирования; существующие артефакты не перезаписываются.
- Скилл не реализует решение созданных задач в коде.

## Procedure

1. Загрузи `artifacts/<run_id>/req-review.json` и `artifacts/<run_id>/requirements.json`.
2. Выбери требования с `readiness == "ready"` из `artifacts/<run_id>/req-review.json`. Зафиксируй список исключенных (`needs_clarification`, `blocked`) с причинами — для отчёта.
3. Для каждого готового требования определи декомпозицию на задачи:
   - если требование атомарно — одна задача;
   - если требование содержит несколько независимых бизнес-правил/сценариев — раздели на несколько задач, каждая со ссылкой на `requirement_id`.
4. Для каждой задачи сформируй обязательные поля:
   - `title` — краткое, глагольное, однозначное;
   - `description` — что и зачем, со ссылкой на `requirement_id` и `source_quote`;
   - `acceptance_criteria[]` — проверяемые критерии приемки, выводимые из бизнес-правил;
   - `requirement_refs[]` — список `requirement_id`, на которых основана задача;
   - `type` — `feature` / `bug` / `tech_debt` / `spike` (по умолчанию `feature`);
   - `priority` — `low` / `medium` / `high` / `critical` (обосновать, если выше `medium`);
   - `depends_on_tasks[]` — массив `task_id`;
   - `depends_on_requirements[]` — массив `requirement_id`;
   - `out_of_scope[]` — что явно не входит в задачу (если есть риск расширения).
5. Проверь трассируемость: каждая задача ссылается хотя бы на один `requirement_id` из готовых; каждое готовое требование покрыто хотя бы одной задачей (либо явно зафиксировано, почему не покрыто).
6. Проверь отсутствие дубликатов: две задачи не должны покрывать один и тот же набор `requirement_refs` с одинаковыми `acceptance_criteria`. При коллизии — объединить или уточнить декомпозицию.
7. Присвой каждой задаче стабильный `task_id` (например, `TASK-{n}`), уникальный в пределах артефакта.
8. Сформируй артефакт `artifacts/<run_id>/jira-tasks.json` в соответствии с разделом [Output](#output) и правилами раздела [Rules](#rules).
9. Сформируй сводку `summary` (сколько задач, сколько требований покрыто, сколько исключено и почему) — для итогового `summary.md` агента.

## Rules

- Используй информацию строго из `artifacts/<run_id>/req-review.json` и `artifacts/<run_id>/requirements.json`. Основание для задачи — требование с `readiness == "ready"` в `req-review`; текст и `source_quote` — из `requirements` по `requirement_id`.
- Используй только требования с `readiness == "ready"`; требования с `blocked` / `needs_clarification` не включай в `tasks[]`, а фиксируй в `excluded_requirements[]` с причиной.
- Не выдавай предположения за подтвержденные факты.
- Для каждого вывода указывай `requirement_id` и `source_quote` (дословный фрагмент исходного требования).
- Неоднозначности, противоречия, неполнота данных, риски и открытые вопросы зафиксированы явно.
- Не создавай задачи с одинаковым набором `requirement_refs` и идентичными `acceptance_criteria`.

## Non-goals

Ограничения для навыка:

- Не создает задачи в Jira (это делает агент через инструмент Jira по артефакту).
- Не публикует задачи в Jira, не проверяет дубликаты в Jira и не заполняет `jira_issue_id` / `jira_issue_key` / `publication_status` — это этап публикации агента (шаги 6–7 агентной инструкции).
- Не взаимодействует с Confluence, Jira, Qase.
- Не проектирует тест-кейсы и тестовые данные.
- Не изменяет и не удаляет `artifacts/<run_id>/req-review.json` и `artifacts/<run_id>/requirements.json`.
- Не принимает бизнес-решений и не разрешает противоречия.

## Output

Артефакт `artifacts/<run_id>/jira-tasks.json`, валидный по шаблону `templates/jira-tasks-schema.json`. Поля публикации (`jira_issue_id`, `jira_issue_key`, `publication_status`) заполняет агент на этапе публикации; скилл их не создаёт и не изменяет.

Проверь артефакт командой `python3 tools/validate_artifacts.py artifacts/<run_id>/jira-tasks.json`; артефакт считается валидным только при коде возврата 0. При ошибке валидации — исправь артефакт либо приостанови выполнение и эскалируй `qa-orchestrator`.

## Completion Criteria

- Все требования с `readiness == "ready"` из входного `req-review` покрыты задачами (либо явно зафиксированы в `excluded_requirements[]` с причиной).
- Для каждой задачи заполнены `task_id`, `title`, `description`, `acceptance_criteria[]`, `requirement_refs[]`, `type`, `priority`.
- Каждый `requirement_ref` существует в исходном `requirements`-артефакте; каждый `source_quote` дословно присутствует в требовании.
- Дубликатов нет (проверено по `requirement_refs` + `acceptance_criteria`).
- Артефакт валиден по `templates/jira-tasks-schema.json`.
- Артефакт готов к публикации: обязательные поля заполнены; поля публикации (`jira_issue_id`, `jira_issue_key`, `publication_status`) на этом этапе отсутствуют и их отсутствие не является нарушением критериев скилла.
- Сводка `summary` заполнена: `total_tasks`, `total_requirements_ready`, `covered_requirements`, `excluded_requirements` (с причинами).
