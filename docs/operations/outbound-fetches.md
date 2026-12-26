---
class: operations
subject: the public destination boundary for previews and media
owns: []
links:
  - {to: docs/design/security/README.md, rel: uses}
---

# Public destination boundary for previews and media

External preview and media URLs may connect only to public destinations. This is a connection property, independent of content
filter settings. Internal service HTTP and the separately accepted computer
sandbox limitations remain unchanged.

## Preview and media

`nora.infra.public_http.PublicTCPConnector` checks every numeric answer returned
by aiohttp's connection resolver, including cached answers and IP literals. An
empty answer set or any non-global, multicast or reserved address refuses the
connection. IPv4-mapped IPv6 addresses are judged by their embedded IPv4 address.
The connector passes the vetted numeric addresses to aiohttp without rewriting
the URL: Host, TLS SNI and certificate hostname verification remain intact.

Both `OpenGraphPreviewSource` and the generic vision downloader use this
connector for the complete session. Their existing URL/hop checks and byte/time
ceilings still apply. Redirect destinations and preview images use the same
connection policy. A failed connection yields no preview or unavailable media;
it never supplies guessed metadata.

## The shared gateway

`http-egress`, a Smokescreen, selects a vetted public numeric address and dials that address; mixed
DNS may select a public answer. HTTP Host and HTTPS tunnel TLS/SNI/certificate verification remain
end-to-end. Only destination ports 80 and 443 are supported, and client onward-proxy headers are
refused. The page scraper's containers have no other way out. Preview and media keep their stricter
whole-answer-set guard and do not use it.

## Focused regression evidence

`tests/integration/test_public_fetches.py` exercises real aiohttp preview/media
requests with controlled DNS and a socket-level route for a synthetic public
address. It observes server hits, including public success, denied DNS changes,
redirect/image destinations, literals/mixed answers, Host/SNI and certificate
hostname mismatch. It never sends to a real public host.

See [shared gateway operations](../../deploy/http-egress/README.md) for packaging,
sbx preparation, limits and rollback. DNS/stream/browser obligations not measured
by this check remain rollout prerequisites; a green source test is not adoption.
