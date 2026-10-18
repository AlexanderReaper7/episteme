# 0064. The app shows its own notifications, over UnifiedPush through ntfy

- Date: 2026-10-18
- Status: built 2026-10-18. Delivery and decryption watched on the phone the same day; a tap not yet (see [verification.md](../verification.md))
- Amends: [0056](0056-the-phone-is-told-twice-a-day.md). The two events, their crons, and the rule that a notification never fails its work all stand. What changes is the transport and who draws the notification.
- Rule: `notify.publish(kind, title, message, priority=, path=)` pushes to every row of `push_endpoints`, encrypted to that device's keys (RFC 8291). The Android app registers each device through `POST /api/push/endpoints` and draws the notification itself, on one channel per `kind`. No row is the off switch.

## Context

Until now the digest and lunch went to two ntfy topics, and the ntfy app drew them. A tap opened the `click` URL in the browser. Since 0061 there is a native reader, so a tap on the lunch notification could open `/c/matsedel` at today inside the app, and a tap on the digest could open the feed. Neither happens while the ntfy app owns the notification.

UnifiedPush lets an app receive pushes through a distributor that another app provides. The ntfy app on the phone is a distributor already. It gives the Episteme app an endpoint on the server set as its "Default server", for example `https://ntfy.java-tint.ts.net/upAbC123?up=1`. A POST to that endpoint is handed to Episteme's `PushService` instead of being drawn by ntfy.

## Decision

**UnifiedPush, with the ntfy app as the distributor.** The app links `org.unifiedpush.android:connector` 3.3.5 and registers on every launch, as the connector recommends. The distributor answers every registration with the endpoint again, so an endpoint the server never received (Tailscale off, server down) arrives on the next launch without any retry logic. `EpistemePushService.onNewEndpoint` posts it, `onUnregistered` deletes it, and `onMessage` draws the notification.

**The topics are replaced, not kept alongside** (the reader's choice, 2026-10-18). Keeping both would put every event on the phone twice. What the two topics did, letting lunch be muted without the digest, is now two Android notification channels, `digest` and `lunch`, which Android's own settings can silence one at a time. `notify.Kind` on the server and `Notifications.CHANNELS` in the app are the same list, and `tests/test_notify.py` reads the app's ids out of its Kotlin source to keep them equal.

**A push carries the notification, not a request to fetch it** (the reader's choice). The body is `{kind, title, message, priority, path}`, and the app shows it without a network call. A push that only woke the app to fetch would show nothing whenever the phone could not reach the server at that moment, which on a tailnet phone is not rare. `path` is a path on this app and goes through the same `route()` as a tapped link. Lunch sends `/c/matsedel#day-…`, which opens the WebView at the day. The digest sends none, which opens the feed. That replaces `notify.link` and `public_base_url`: the app knows its own base URL, and the server no longer has to.

**Every push is encrypted to the device** (the reader's choice; the agent recommended plaintext). The connector generates a P-256 key pair and an auth secret per registration and hands the public half over with the endpoint. `notify.encrypt` implements RFC 8291's `aes128gcm` in one record, directly on `cryptography`. With encryption, ntfy's cache holds ciphertext, and a message the app cannot decrypt was not written by this server, so the app drops it (`PushMessage.decrypted`). `tests/test_notify.py` checks the function byte for byte against the RFC's worked example in section 5, with the example's fixed sender key and salt. It also decrypts as the phone would.

**One row per device** (the reader's choice). `push_endpoints(url unique, p256dh, auth, registered_at)`. The phone and the emulator can both be registered, and a registration from one does not silence the other. A repeat of the same URL replaces the keys. A row goes away when the app reports that its distributor unregistered it, or when the push service answers 404 or 410. Any other failure keeps the row, because a server that is down today is not a device that left. Registration refuses, with a 422, a URL that is not absolute http(s), a key that is not a P-256 point (RFC 8291 §7 requires the check), and an auth secret that is not 16 bytes. A bad key found at registration is an error the app logs. Found at 06:00, it would be a warning nobody reads.

**Our ntfy is reached by the address the worker has.** ntfy writes its `base-url`, the tailnet name, into every endpoint it hands the phone. The containers have no tailscale client and cannot resolve that name. An endpoint under `NTFY_PUBLIC_URL` is therefore POSTed to `NTFY_BASE_URL` (`http://host.docker.internal:6003`) with the same path and query. Any other endpoint is used as given. The match includes the `/` after the origin, so `ntfy.java-tint.ts.net.evil` is not ours.

**The token goes to our ntfy only, and its account writes `up*`.** The server's `auth-default-access` is `deny-all`. ntfy's documentation says to grant anonymous write on `up*`. Instead, the `episteme` account that already publishes gets `ntfy access episteme 'up*' write-only`, and `deliver` sends its bearer token only to an endpoint it rewrote. A device may register a different distributor, and our token is not for anyone else's server.

**One push is at most 4096 bytes.** That is UnifiedPush's delivery promise and ntfy's limit on an `up*` topic. The ciphertext adds 103 bytes, so `payload` cuts the message, never the title or the path, to 3993 bytes of JSON and ends it with `…`. Today's longest message, a digest with five headlines of 90 characters, is under 700.

**Priority keeps ntfy's numbers, and LOW is silent.** The digest's wording was written against ntfy's scale. The app shows priority 2 and below without sound or vibration, as the ntfy app did. "Nothing new" stays a heartbeat. The emoji tags went with the topics: they were ntfy's decoration, and the app's notification carries the mark.

**The small icon is generated from the mark.** `tools/build_android_icon.py` also writes `drawable/ic_notification.xml`. It holds the octahedron's four faces in white, each face's brightness becoming its opacity from 0.4 up, centred in the 20dp live area of a 24dp icon. Android draws a small icon from its alpha alone, so the field lines would be hairlines, and faces at their own colours would read as one flat diamond. `tests/test_icons.py` fails when the file is stale.

## Rejected

- **Keep the topics and add UnifiedPush.** Every event twice on the phone, unless one ntfy subscription is muted by hand.
- **A push that tells the app to fetch.** The text would always match the server, but nothing would show when the server cannot be reached at the moment of the push.
- **Plaintext pushes.** No new dependency, and the ntfy server is the reader's own, where the topics already carried the same text in plaintext. Rejected by the reader in favour of encryption.
- **One endpoint in `app_state`.** No migration, but registering the emulator would silence the phone.
- **Anonymous write on `up*`, as ntfy's documentation suggests.** Anyone on the tailnet who learned an endpoint could post to it. Encryption would make the app drop such a post, but the token makes the server refuse it in the first place.
- **Giving the containers the tailnet name.** The endpoint is HTTPS through DockTail's `tailscale serve`, which a container without a tailscale client cannot reach. The rewrite is one string comparison.
- **`pywebpush` or `http-ece`.** pywebpush brings `aiohttp`, `requests` and `py-vapid` for one function. http-ece is a thin wrapper over the same three `cryptography` calls (ECDH, HKDF, AES-GCM) and was last released in 2024. The RFC's example is the check that the direct version is right.
- **VAPID.** ntfy does not ask for it, and the registration passes none.

## Consequences

- `NTFY_TOPIC_DIGEST`, `NTFY_TOPIC_LUNCH` and `PUBLIC_BASE_URL` are gone, and `NTFY_PUBLIC_URL` is new. `notify.enabled()` is gone too. With no device registered, `publish` returns False after one query.
- strix's desktop, which subscribes to `episteme` and `episteme-lunch` (nixcfg `hosts/strix/default.nix`, `mine.ntfy.topics`), no longer receives either event.
- The app asks for `POST_NOTIFICATIONS` on each launch until it is granted. Refused, pushes still arrive and are dropped with a log line.
- A distributor other than ntfy works without any change on the server, as long as the worker can reach its endpoint.
- **The ntfy app registers on its "Default server", which is `https://ntfy.sh` until it is set.** Found on 2026-10-18, when the first registration landed there. Such an endpoint still works, with no token and ciphertext only, but delivery then runs through ntfy.sh. Changing the default does not move an existing registration: ntfy reuses a connector's subscription, so the app has to be unregistered once (verification.md has how) and launched again.
