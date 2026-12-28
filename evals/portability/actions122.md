# №122. Проверки через GitHub Actions

[Публичная ветка](https://github.com/msemerkov/deliver-plugin/tree/lab/122/native-72239d5)
создана отдельным корневым коммитом. Ветка содержит только
[workflow](actions122.yml), стенд, эталонные данные и три TAR.
Обычный push в main и pull request эти задания не запускают.
[Ручной запуск workflow_dispatch](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/manually-run-a-workflow)
требует workflow в основной ветке. Для первого прогона использован push
в lab/122/**. Для повтора того же коммита доступен Re-run all jobs.

## Итог

[Задания](github122/jobs.json) и все шесть журналов проверены по
[одной попытке](github122/run.json) запуска 51768463837. Оба прогона на
каждой платформе сохранили ревизию 1 при откате и дошли до review.

| Раннер | Результат | Зачёт |
|---|---|---|
| ubuntu-24.04 | [2/2](github122/evidence-linux-x86_64-1/pair.json) | Нативный контейнер Linux x86_64 |
| macos-26 | [2/2](github122/evidence-darwin-arm64-1/pair.json) | Совместимость Apple Silicon |
| macos-15-intel | [2/2](github122/evidence-darwin-x86_64-1/pair.json) | Совместимость Intel Mac |

Для повторной проверки сохранённых журналов без сети из корня проекта

```bash
python3 -BS evals/portability/verify_actions122.py evals/portability/github122 fb3c432a6db5f2cfd07d8cf0fcfb86f32792fd36
```

## Что проверяем

[Стандартные раннеры](https://docs.github.com/en/actions/reference/runners/github-hosted-runners)
для публичного репозитория не расходуют платные минуты. Одна VM на цель,
два последовательных прогона внутри неё. Матрица продолжает остальные
платформы при отказе одной. Лимит задания 20 минут. Токен имеет только
contents: read, checkout не сохраняет его в Git. Комплекты публичны.
В артефакты записываются только сводка и журналы сроком на семь дней.

- **ubuntu-24.04**. Архитектуру x64 подтверждают метка GitHub,
  RUNNER_ARCH, uname хоста, локальный Docker Engine, образ и гостевая
  система. Сеть нужна для получения исходного образа и пакетов до проверки.
  [Минимальный образ](Dockerfile.122) собирается без сети.
  [Два свежих контейнера](run-native122.sh) создаются по одному идентификатору
  образа с UID 10001, без монтирования checkout, сети, capabilities и записи
  в корневую ФС. Контейнер получает проверенный TAR через stdin.
  Принят нативный контейнерный зачёт по заявленной GitHub архитектуре VM.
  Физическая машина провайдера отдельно не инспектировалась.
- **macos-26 и macos-15-intel**. Проверяется архитектура процесса и
  отсутствие трансляции Rosetta. Каждый запуск получает новую распаковку,
  HOME и sandbox-exec с запретом сети, внешней записи и запуска системного
  Python по типовым путям. Выполняется lifecycle.sh из комплекта.
  Результат имеет отдельный формат compatibility-only. Чистая установка
  без инструментов разработки и административных прав на стандартном
  образе не подтверждается. Два запуска делят одну VM. Для зачёта остаются
  [два чистых восстановления на каждой архитектуре](native122.md).

## Подготовка и проверка

[Подготовка](actions122.py) работает локально, требует сверенных комплектов
в evals/results/122 и нового выходного каталога. Не отправляет файлы.

```bash
python3 -BS evals/portability/actions122.py stage "$new_directory"
```

[Запуск 51768463837](https://github.com/msemerkov/deliver-plugin/actions/runs/51768463837)
собран из коммита fb3c432a6db5f2cfd07d8cf0fcfb86f32792fd36.
[Проверка журналов](verify_actions122.py) сверяет запуск, попытку, задания,
хеши TAR и журналов, архитектуры, границы изоляции и итоговые строки
жизненного цикла. Для полной повторной попытки обновить номер запуска
при необходимости. Частичные повторы с разными номерами попыток не смешивать.

```bash
set -eu
run=51768463837
commit=fb3c432a6db5f2cfd07d8cf0fcfb86f32792fd36
out=$(mktemp -d)
api=repos/msemerkov/deliver-plugin/actions/runs/$run
gh api "$api" --jq '{id,head_sha,event,head_branch,conclusion,run_attempt}' > "$out/run.json"
gh api "$api/jobs" --jq '{jobs: [.jobs[] | {name,labels,run_id,head_sha,run_attempt,conclusion,id}]}' > "$out/jobs.json"
gh run download "$run" -R msemerkov/deliver-plugin -D "$out" -p 'evidence-*'
python3 -BS evals/portability/verify_actions122.py "$out" "$commit"
```

[Первый запуск](https://github.com/msemerkov/deliver-plugin/actions/runs/51767723222)
прошёл на Linux x86_64 и Intel Mac. macos-15 для arm64 оставался в очереди
больше пяти минут. После успешного второго запуска первое задание arm64 отменено. В следующем коммите изменены только пул arm64 на
macos-26 и версии checkout и upload-artifact из-за предупреждения GitHub
о Node 20. SHA-256 трёх TAR остались прежними. Результаты разных запусков
не объединяются.
