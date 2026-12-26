// The tabs that aren't in every copy of the app (ADR-0045, shared/addons.py). Vite looks in addons/ when it builds: without that folder this
// list is empty, and nothing else in the window knows the difference.
//
// addons/<name>/ui/index.js gives { tab, label, order, create(app) }. create() is called once, with the window open, and returns:
//   View, Rail, Context, Home   its components; each gets the returned object itself as `addon`
//   opened()                    its tab was opened
//   poll                        { every, run } while its tab is open
//   home()                      Home is open: now, and every 30 seconds
//   started(), locked()         after a login, and when the window locks
//   stirred({ force })          Cerys did something: what it shows may have changed
//   event(event)                an event from the gateway; true when it was its own
//   deletes, deleted(what, id)  { what: (id) => command } for what has a command of its own, and what to load again afterwards
//   openSection(section)        a link from Settings or the palette; `keys` = [label, section] puts one in Settings
//   palette                     [{ id, label, run }] for the command palette
//   search                      [label, (words) => …], likewise
//   chip, status, trail     getters: a few words in the top bar and the status bar, rows on Home's ribbon
// Everything but the tab itself is optional.
export const ADDONS = Object.values(import.meta.glob("../../../../../addons/*/ui/index.js", { eager: true }))
  .map((module) => module.default)
  .sort((a, b) => a.order - b.order);
