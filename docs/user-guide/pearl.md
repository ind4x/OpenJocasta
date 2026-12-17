# Pearl CLI Integration

Jocasta includes a thin `jocasta pearl` wrapper for Pearl's native command
line tools. It does not replace Pearl's node or wallet; it makes the common
commands discoverable from the same CLI users use for mining.

## Binary Discovery

`jocasta pearl` looks for `pearld`, `oyster`, and `prlctl` on `PATH`, then under
`$PEARL_HOME/bin`.

```bash
export PEARL_HOME=/path/to/pearl
jocasta pearl doctor
```

## Native Pass-Through

Use pass-through commands when you need the full Pearl surface:

```bash
jocasta pearl node -- --help
jocasta pearl wallet -- --help
jocasta pearl ctl -- --help
```

These map directly to:

| Jocasta command | Pearl binary |
|---|---|
| `jocasta pearl node` | `pearld` |
| `jocasta pearl wallet` | `oyster` |
| `jocasta pearl ctl` | `prlctl` |

The command format is always `jocasta pearl <command>`. Pearl-native arguments
go after that command. Use `--` before Pearl arguments when the arguments begin
with dashes and you want to make the pass-through boundary explicit.

## Wallet Address Helper

If Oyster is already running, generate a mining address through wallet RPC:

```bash
jocasta pearl address \
  -u rpcuser \
  -P rpcpass \
  -s localhost:44207
```

The helper uses `prlctl --wallet` and defaults to `--notls`, which matches the
local validation flow. Use `--tls --skipverify` if your Oyster RPC endpoint is
serving TLS with a local certificate.

## Boundary

`jocasta mine` is the Jocasta mining lifecycle. `jocasta pearl` is an escape
hatch to Pearl's native node, wallet, and RPC tools. For advanced node or
wallet administration, Pearl's own help output is the source of truth.
