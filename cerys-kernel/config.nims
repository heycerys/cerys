# Cerys kernel build profile (ADR-0002).
#
# Nim is pinned to 2.2.14 in cerys_kernel.nimble. `-d:danger` and pointer casts are
# forbidden; see scripts/check-nim-profile.sh.

switch("mm", "orc")
switch("path", "$projectDir/src")
switch("path", "$projectDir/../bindings/nim/cerys_contracts")

# Checks stay on, including in release builds.
switch("objChecks", "on")
switch("fieldChecks", "on")
switch("rangeChecks", "on")
switch("boundChecks", "on")
switch("overflowChecks", "on")
switch("assertions", "on")

switch("hints", "off")
switch("warnings", "on")
