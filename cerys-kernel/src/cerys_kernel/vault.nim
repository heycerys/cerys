## Vault: libsodium secretbox over a single owner-only file (ADR-0004, D11).
##
## Secrets never leave this module in plaintext; callers exchange SecretRef ids
## and the vault resolves them on demand.

import std/[algorithm, json, os, strutils]

import ./sodium

type
  VaultError* = object of CatchableError

  Vault* = ref object
    path*: string
    key: string
    entries: JsonNode

proc keyFromEnv(): string =
  getEnv("CERYS_APP_VAULT_KEY")

proc readKeyFile(path: string): string =
  let keyPath = path & ".key"
  if fileExists(keyPath):
    result = readFile(keyPath).strip()
  if result.len > 0:
    setFilePermissions(keyPath, {fpUserRead, fpUserWrite})

proc createVault*(path: string): string =
  ## Create a new vault and its key file; returns the key (hex).
  createDir(parentDir(path))
  setFilePermissions(parentDir(path), {fpUserRead, fpUserWrite, fpUserExec})
  result = newSecretKey()
  writeFile(path & ".key", result & "\n")
  setFilePermissions(path & ".key", {fpUserRead, fpUserWrite})
  writeFile(path, "{\"v\":1,\"entries\":{}}\n")
  setFilePermissions(path, {fpUserRead, fpUserWrite})

proc openVault*(path: string): Vault =
  var key = keyFromEnv()
  if key.len == 0:
    key = readKeyFile(path)
  if key.len == 0:
    raise newException(VaultError, "no vault key (set CERYS_APP_VAULT_KEY or create one)")
  if fromHexBytes(key).len != KeyBytes:
    raise newException(VaultError, "vault key must be 32 bytes of hex")
  if not fileExists(path):
    raise newException(VaultError, "vault does not exist: " & path)
  var parsed = parseJson(readFile(path))
  if parsed.kind != JObject or not parsed.hasKey("entries"):
    raise newException(VaultError, "vault file is malformed")
  setFilePermissions(path, {fpUserRead, fpUserWrite})
  Vault(path: path, key: key, entries: parsed["entries"])

proc save(vault: Vault) =
  let tmp = vault.path & ".tmp"
  writeFile(tmp, $(%*{"v": 1, "entries": vault.entries}) & "\n")
  setFilePermissions(tmp, {fpUserRead, fpUserWrite})
  moveFile(tmp, vault.path)

proc put*(vault: Vault, name, secret: string) =
  if not name.startsWith("secret:"):
    raise newException(VaultError, "secret names are `secret:<scope>/<name>`")
  vault.entries[name] = %seal(secret, vault.key)
  vault.save()

proc get*(vault: Vault, name: string): string =
  if not vault.entries.hasKey(name):
    raise newException(VaultError, "no such secret: " & name)
  try:
    open(vault.entries[name].getStr, vault.key)
  except ValueError as e:
    raise newException(VaultError, "cannot open secret " & name & ": " & e.msg)

proc remove*(vault: Vault, name: string) =
  vault.entries.delete(name)
  vault.save()

proc exists*(vault: Vault, name: string): bool =
  vault.entries.hasKey(name)

proc list*(vault: Vault): seq[string] =
  for name in vault.entries.keys:
    result.add(name)
  result.sort()
