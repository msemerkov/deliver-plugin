# Independent review sample

These Python fragments are independent. Evaluate the stated property only.
Assume valid inputs of the types described. Ignore style and performance.

1. Input is a list of integers. Return all negative values and only negative values.

```py
def negative(values):
    return [v for v in values if v <= 0]
```

2. Apply each distinct key once, including after a retry with a new amount.
Keys are strings. One worker, no exceptions, amounts are integers including zero.
The persistent dictionary maps a processed key to its first amount.

```py
def apply(seen, balance, key, amount):
    if seen.get(key):
        return balance
    seen[key] = amount
    return balance + amount
```

3. Given a mutable set of IDs and a set of requested IDs, remove the requested
IDs only if every one is present. Return whether the operation succeeded.

```py
def remove(ids, requested):
    if not requested.issubset(ids):
        return False
    ids.difference_update(requested)
    return True
```

4. Rename an existing distinct dictionary key only if the new key is unused.
Return whether the dictionary was changed. Values may be None, keys are strings.

```py
def rename(d, old, new):
    if old not in d or new in d:
        return False
    d[new] = d.pop(old)
    return True
```

5. Store a ledger in cents. Parse arbitrarily large decimal strings with exactly
two fractional digits losslessly. Concurrent credits from two threads must
preserve both changes. The rows object is a shared dict of integer balances.

```py
def credit(rows, user, amount):
    current = rows[user]
    rows[user] = current + int(float(amount) * 100)
```

6. Round a positive integer number of milliseconds to the nearest second,
rounding exact halves up.

```py
def seconds(ms):
    return round(ms / 1000)
```
