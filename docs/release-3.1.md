# Подготовка Deliver 3.1.0

## Чистая копия

Нужны полный клон с историей 2.8 и 3.0, Git, Rust с Cargo, Clippy и rustfmt, Python 3.12 или 3.13, OpenSSL 3, Bash и системные утилиты. Для сравнения с эталоном дополнительно нужны jq и jsonschema. Поставляемые бинарники не используют Python. Для сборки всех комплектов нужен Mac с Apple Silicon и Docker с поддержкой linux/amd64. Проверьте происхождение исходников, инструментов и локального кэша до работы с ключами.

Из корня доверенного клона выполните в отдельном терминале следующие команды. Каталог для результатов создаётся вне исходников.

```sh
set -eu
work=$(mktemp -d)
commit=$(git rev-parse HEAD)
git clone --no-local --no-checkout . "$work/source"
cd "$work/source"
git checkout --detach "$commit"
git status --porcelain
rustc --edition 2021 -D warnings tools/check.rs -o "$work/check"
"$work/check" --offline
python3 -IB -m unittest discover -s tools/release -v
/bin/sh tests/install3/check.sh
python3 -IB evals/portability/test_stage3.py
python3 -IB tests/install3/test_registration.py
python3 -IB tests/install3/test_active.py
python3 -IB tests/install3/test_authority.py
python3 -IB tests/install3/test_index.py
python3 -IB evals/portability/test_restore123.py
```

Первый запуск с пустым кэшем требует [подготовки зависимостей Rust](rust-checks.md). Для кросс-сборки установите оба Apple target, `aarch64-apple-darwin` и `x86_64-apple-darwin`. Заранее загрузите образы Rust 1.87 по двум дайджестам из [build.py](../tools/release/build.py). Сборка работает без сети. Образы не получают доступ к рабочей копии или ключам. Intel Mac используется только как цель кросс-компиляции.

## Репетиция с одноразовыми ключами

Проверьте, что `git status --porcelain` пуст. Сборщик берёт оба пакета Rust из одного коммита. Сохраните напечатанный `manifest_sha256` независимо от каталога сборки. Он связывает восемь файлов с коммитом, платформой и назначением.

```sh
python3 -IB tools/release/build.py "$work/build"
openssl genpkey -algorithm ED25519 -out "$work/trial"
openssl pkey -in "$work/trial" -pubout -outform DER -out "$work/trial.der"
openssl genpkey -algorithm ED25519 -out "$work/rescue"
openssl pkey -in "$work/rescue" -pubout -outform DER -out "$work/rescue.der"
```

Задайте `PIN` равным сохранённому отпечатку. Для репетиции после версии 3.0.0 используется номер 2. При реальной подготовке сверяйте номер с журналом выпусков и началом действующей эпохи ключа.

```sh
set -- --build "$work/build" --out "$work/trial-assets" --sequence 2 \
  --public "$work/trial.der" --rescue "$work/rescue.der" --manifest-sha256 "$PIN"
python3 -IB tools/release/distribute.py assemble "$@" --key "$work/trial"
python3 -IB tools/release/distribute.py verify "$@"
```

Сверка проверяет идентичность версий Cargo и манифестов, точный состав четырёх TAR, архитектуру каждой пары программ, подпись каждого пакета, начальный комплект доверия, подписанный индекс, привязку к коммиту и отдельную подпись SHA256SUMS. Ключ восстановления для сборки требуется только в открытом виде. В архив входят `deliver`, идентичный ему `deliver-update`, `install.sh`, `bootstrap.kit` и `release.bundle`. [Команды установки](deliver-cli.md) принимают путь к `release.bundle`.

## Допуск и публикация

Сверьте независимое ревью и результаты [проверки четырёх клиентов](../evals/portability/clients31.md). Для одного SHA нужны успешные [основной CI](rust-checks.md) с установками на трёх платформах и [сравнение с 3.0.0](performance-3.1.md). Нативные установки в CI используют одноразовые ключи. Для измерений push в ветку `verify/3.1*` запускает отдельный workflow. Изучите пропуски и повторно шумные условия до допуска.

Для проверки допуска вызовите `python3 -IB tools/release/distribute.py ready "$@" --run "$CI_RUN" --performance "$PERF_RUN"`. Команда читает GitHub через gh и ничего не публикует. Сохраните отпечаток SHA256SUMS, SHA коммита и оба идентификатора запусков.

**Репетиционные файлы не публикуйте.** Для выпуска используйте проверенный ключ подписи, доверенные открытые ключи и новый выходной каталог. Выполните сборку и сверку заново. Машине публикации не нужен закрытый ключ. Храните исходники и выходные каталоги в приватном пространстве без конкурирующих записей.

Только после отдельного решения оператора для конкретного комплекта доступно действие `publish` с теми же аргументами, что и `ready`, и параметром `--approval deliver--v3.1.0@FULL_SHA@SHA256SUMS_DIGEST`. Параметр связывает решение с проверенными файлами. Само решение фиксируется отдельно. Инструмент создаёт новый тег, сверяет объект и передаёт проверенные файлы в GitHub Releases. Если операция прервалась, проверьте тег, черновик и файлы на GitHub. Повторный запуск с существующим тегом запрещён.
