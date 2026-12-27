# Changelog

## 1.1.0 — 2026-12-27

- Sign-in and the Authentik sync: a person's preferred name (the OIDC `nickname` claim, the Authentik
  user attribute `nickname`) is used as their player name when one is set. A `nickname` that is only
  the username (Authentik's default) is ignored.

## 1.0.0 — 2026-12-20

First versioned release of Game Night. Until now the only image tag was `latest`; this release adds
pinned tags:

```
ghcr.io/rbibby53/boardgame-tracker:1.0.0
ghcr.io/rbibby53/boardgame-tracker:1.0
```

It includes the recent hardening and dependency updates (#9, #10). See the README for features
and setup.
