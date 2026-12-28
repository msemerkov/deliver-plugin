# Проверка схем состояния и событий

Пакет для тестов использует Rust 1.87 и отдельный Cargo.lock. Исходные схемы v2 проверяются по метасхеме Draft 2020-12. Валидатор читает один полный JSON состояния из стандартного ввода. Схема событий зарегистрирована локально по её `$id`. Запросы к сети и к файлам через `$ref` отключены. Как и в эталоне 2.8, `format` служит аннотацией. Проверка самой контрольной суммы остаётся задачей движка.

Из каталога `engine-rs` выполните один раз `cargo fetch --locked --manifest-path schema-tests/Cargo.toml`. После загрузки зависимостей доступны автономные проверки.

```sh
cargo test --locked --offline --manifest-path schema-tests/Cargo.toml
cargo build --locked --offline --manifest-path schema-tests/Cargo.toml
DELIVER_SCHEMA_VALIDATOR="$PWD/schema-tests/target/debug/validate-deliver-state" \
  cargo test --locked --offline --test checks --test proof -- \
    test_named_test_only_red test_light_gate_resume_and_replay test_resume_and_read_only
```

При нестандартном `CARGO_TARGET_DIR` укажите фактический путь к бинарнику. Если переменная `DELIVER_SCHEMA_VALIDATOR` отсутствует, у четырёх тестов остаются только локальные проверки инвариантов. Для полного зачёта требуется запуск с переменной. Пустое значение и неверный ответ приводят к ошибке. Валидатор с аргументом `valid` либо `invalid` возвращает код 0 и указанное слово только при совпадении результата. Синтаксические ошибки JSON всегда приводят к отказу.
