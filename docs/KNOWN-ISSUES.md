# Known issues in ntests itself

Issues in ntests, not in the sites it tests. The readiness check counts open rows of severity high or critical; a release
needs none. Close a row by changing its status to `fixed` with the commit.

| Issue | Severity | Status | Notes |
|---|---|---|---|
| A first visit to a site does not always make a sign-in case, so a sign-in that drops the user can be missed on visit one | medium | open | Found on later visits; the first-visit bar allows it (6 of 7). |
| A list reordered by dragging and not kept is not always checked after a reload | medium | open | The widget bar allows it (16 of 17). |
| Offline setup cannot build the app's screens when the local package store lacks a package | low | open | `setup.ps1` says so; setting up online downloads them. |
| Few functional cases run on sites where forms are off, as most smoke cases need forms | low | open | By design on sites you don't own; allow forms on your own test environment. |
