# Apache-2.0 License and Brand Reservation

Purrcy licenses 100% of its source code—across the Linux **Host Node**, Web/PWA **Paired Device**, and Android **Paired Device**—under the **Apache License, Version 2.0 (`Apache-2.0`)** at the repository root (`LICENSE`), paired with a root `NOTICE` file crediting `Purrcy (https://purrcy.ai) — created by Mohamed Anwer (https://anwr.dev)` and reserving the "Purrcy" name and feline mascot artwork as all-rights-reserved. Because a repository's open-source license is difficult to change once external contributions land, we record this decision and its trade-offs explicitly.

## Considered Options

- **Apache License, Version 2.0 (`Apache-2.0`) + `NOTICE` brand reservation**: Chosen. `Apache-2.0` is a widely trusted OSI-approved permissive license with zero corporate adoption friction and clears all OSI-gated open-source ecosystem and grant programs. Compared to shorter permissive licenses, it provides an express patent grant with defensive patent retaliation (§3), explicit inbound=outbound contribution terms (§5) that eliminate the need for a CLA or DCO, mandatory attribution preservation via `NOTICE` (§4(d)), and an explicit trademark carve-out (§6) that pairs cleanly with reserving the "Purrcy" name and mascot artwork.
- **MIT License**: Rejected. While simple and permissive, MIT lacks an express patent license and retaliation clause, has no `NOTICE` attribution mechanism, and omits explicit trademark reservation language—leaving brand boundaries and patent terms more ambiguous for both contributors and downstream users.
- **GNU AGPLv3**: Rejected. Strong network copyleft adds evaluation friction for individual and corporate self-hosters and creates unnecessary licensing complexity for a local-first personal AI companion whose value comes from running privately on the user's own **Host Node** rather than preventing hosted SaaS clones.
- **Source-available or non-OSI licenses (e.g., BSL, Elastic License)**: Rejected. Non-OSI licenses disqualify Purrcy from open-source community programs and undermine the trust and auditability expected of a self-hosted personal companion.

## Consequences

- **Permissive code reuse with patent and contribution clarity**: Anyone can inspect, self-host, modify, and redistribute Purrcy's source code under `Apache-2.0` with express patent protection (§3) and automatic inbound=outbound contribution licensing (§5), so Purrcy does not require a Contributor License Agreement (CLA) or Developer Certificate of Origin (DCO).
- **Persistent creator attribution**: Downstream distributions and forks must retain `LICENSE` and reproduce the attribution in `NOTICE` (§4(d)).
- **Protected brand and mascot identity**: All rights in the "Purrcy" name, logos, and feline mascot artwork (`web-client/public/mascot/`, `web-client/public/icons/`, and derivative icon assets) remain reserved by Mohamed Anwer under `Apache-2.0` §6 and `NOTICE`; forks must rename the product and replace the mascot artwork.
- **Irreversible baseline for external contributions**: Once external contributors submit patches under `Apache-2.0`, relicensing the codebase would require consent from all copyright holders; future licensing expectations are therefore anchored to `Apache-2.0` from v1 onward.
