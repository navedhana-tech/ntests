# ntests 1.0.0-rc.1: release notes

This is the first release candidate of ntests 1.0. It becomes 1.0.0 once its owner agrees the release criteria
(docs/RELEASE-CRITERIA.md) and the readiness check shows every one met.

## What ntests is

A team of testing agents that works on your own computer. Point it at a website and it learns the site by using it, as a
new tester would, then tests it: what each page and form does, its API, how accessible, fast, stable-looking and secure it
is, and how it works in other browsers, on phones and in other languages. It reports confirmed bugs with the steps to
see them, and tells you whether a build may ship.

Nothing leaves your computer: the agents use a model that runs locally, and your projects, logins and results stay in
your data folder.

## What it can test in 1.0

- **Functional:** pages, forms, sign-in, lists, search, journeys across pages, and business rules it learned from the site.
- **API:** the site's own endpoints, straight on the server: contracts, required fields, sessions, errors.
- **Accessibility:** WCAG 2.2 A and AA, with axe-core and its own checks, keyboard-only use and visible focus.
- **Performance:** Core Web Vitals on every screen, and a light load where you own the environment.
- **Visual:** screenshots compared with a baseline per page and screen size.
- **Security:** passive checks everywhere; active probes only on a test environment you own and allow.
- **Compatibility, mobile web and localization:** Chrome, Edge, Firefox and Safari's engine; phones and tablets; German,
  Arabic and Japanese.

## New since the beta

- Runs survive crashes and sleep: Resume carries on from the next unfinished case.
- Nightly lines can judge the build with the release gate; flaky cases can be quarantined.
- One-command setup, a first-run wizard, and a user guide.
- Fewer false alarms on real sites: ten causes found on public practice sites and fixed for every site.

## Before you rely on it

Read "Known limits" in the user guide: no CAPTCHA solving, forms off by default on sites you don't own, load and active
security tests only on your own test environment, results depend on the local model, and websites only for now.
