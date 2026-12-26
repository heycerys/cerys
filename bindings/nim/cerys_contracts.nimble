version       = "0.1.0"
author        = "Cerys"
description   = "Generated Cerys contract bindings"
license       = "proprietary"
srcDir        = "."
requires      = "nim >= 2.2.14"
task test, "Run contract fixtures":
  exec "nim c -r --mm:orc --path:. tests/t_contracts.nim"
