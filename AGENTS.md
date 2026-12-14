# Проект QAI07 MultiAgentSystem

Проект использует мультиагентную конфигурацию OpenCode.

## Агенты

- `.opencode/agents/qa-orchestrator.md` — `primary`-агент, оркестратор QA-процесса.
- `.opencode/agents/requirement-reviewer.md` — `subagent`, ревью требований.
- `.opencode/agents/task-designer.md` — `subagent`, проектирование задач Jira.
- `.opencode/agents/test-designer.md` — `subagent`, проектирование тестовой модели Qase.

Роли, workflow, ограничения и критерии завершения этапов задаются в инструкциях соответствующих агентов.

## Артефакты и проверка

- Артефакты запуска: `artifacts/<run_id>/`.
- Резервные копии: `backup/<run_id>/`.
- JSON-схемы артефактов: `templates/`.
- Валидация: `python3 tools/validate_artifacts.py`.

## Интеграции

- Confluence: плагин `.opencode/plugins/confluence.ts`, инструмент `confluence_get_page`.
- Jira и Qase: MCP-серверы, настроенные в `opencode.json`.
