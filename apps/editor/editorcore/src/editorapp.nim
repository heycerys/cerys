## `void`, the Nim build of the editor .
##
##   cerys-edit [FILE...]      edit files
##   cerys-edit --version
##   cerys-edit --help

import std/[os, strutils, terminal]
import editorui/[app, config]

proc usage() =
  echo """usage: cerys-edit [FILE...]

A Vim-style terminal editor (Nim build, """ & Version & """).

Ctrl-A    Cerys's panel: start her / move the focus between the editor and her
Her changes lock the screen until decided: A accept all, Y accept, r reject,
          R reject all, S skip, Q quit (rejects the rest); or click the buttons
Ctrl-T    cycle theme;  Ctrl-\  shell pane;  Ctrl-F  file finder
F9        push-to-talk with Cerys (in the editor and in her panel)
:cerys TEXT   say something to her;  :cerys hide|restart|voice|wake
Config: ~/.config/cerys-edit/config.toml (:config)"""

proc main() =
  var files: seq[string]
  for a in commandLineParams():
    case a
    of "--version", "-V":
      echo "cerys-edit " & Version & " (nim)"
      return
    of "--help", "-h":
      usage()
      return
    else:
      if a.startsWith("-") and a != "-" and not fileExists(a):
        stderr.writeLine "cerys-edit: unknown option " & a & " (see --help)"
        quit 2
      files.add a
  if not (isatty(stdin) and isatty(stdout)):
    stderr.writeLine "cerys-edit: needs a terminal"
    quit 1
  var errors: seq[string]
  let settings = loadSettings(configPath(), errors)
  let a = newApp(settings, errors)
  a.openArgs(files, splash = true)
  a.start()
  try:
    a.run()
  except CatchableError as e:
    a.finish()
    stderr.writeLine "cerys-edit: " & e.msg & "\n" & e.getStackTrace()
    quit 1
  except Defect as e:
    a.finish()
    stderr.writeLine "cerys-edit: internal error: " & e.msg & "\n" & e.getStackTrace()
    quit 70
  a.finish()

when isMainModule:
  main()
