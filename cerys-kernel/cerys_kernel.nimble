# Package

version       = "0.1.0"
author        = "Cerys Desktop"
description   = "Cerys kernel: bus, audit, policy, sandbox, RPC"
license       = "Apache-2.0"
srcDir        = "src"
bin           = @["cerysd"]
installExt    = @["nim", "c", "h"]

requires "nim == 2.2.14"

task test, "Run the kernel test suite":
  exec "bash tests/run.sh"
