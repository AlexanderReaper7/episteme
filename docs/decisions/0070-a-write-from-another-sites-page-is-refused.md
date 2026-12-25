# 0070. A write from another site's page is refused

- Date: 2026-12-26
- Status: accepted
- Rule: `web/cross_site.py` refuses a write a browser marks as coming from another site. No route checks this itself, and a request without the browser's headers passes.

## Context

Episteme has no reader login (single user, tailnet only), so whatever the reader's browser can reach, any page open in that browser can write to. The performance and security review of 2026-12-26 tried it: a page on another local port, in Firefox and in Chromium, added an editorial rule, blocked a keyword, started and paused the pipeline and added a source. `/chat/proposal/{id}/resolve?approve=true` was open the same way, and that route is the approval card, the only thing between a model and an effect (0036).

The user, 2026-12-26, on the findings of that review: "any changes that don't affect user visible behavior and are not unnecessary security hardening that needlessly complicates the code are approved."

## Decision

One middleware judges every method except GET, HEAD and OPTIONS:

- `Sec-Fetch-Site`, where the browser sends it: only `same-origin` and `none` pass. `same-site` is refused, because to a browser every other service on the tailnet and every other port of this host is the same site.
- `Origin` against `Host`, where it does not. Browsers leave `Sec-Fetch-Site` out over plain HTTP to anything but loopback.
- Neither header: the request passes. The Android app, InferMux's warden and curl send neither, and none of them can be driven by a web page.

## Rejected

- **A token in every form.** It is state and a template change for what the browser already says.
- **A check per route.** It is a convention that fails silently on the next route, the same reason the approval gate is structural (0036).

## Consequences

A page on another origin that is meant to write here, a dashboard button for example, gets 403. It has to go through a server, or be added in `from_another_site`.

This does not cover a site that points its own hostname at this server (DNS rebinding): the browser then calls the request same-origin. That needs a list of accepted `Host` values, which the user has not decided on.
