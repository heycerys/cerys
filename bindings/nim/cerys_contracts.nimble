version       = "0.1.0"
author        = "Cerys"
description   = "Generated Cerys contract bindings"
license       = "Apache-2.0"
srcDir        = "."
requires      = "nim >= 2.2.14"
task test, "Run contract fixtures":
  exec "nim c -r --mm:orc --path:. tests/t_contracts.nim"
