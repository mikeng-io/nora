# Changelog

## [7.21.54](https://github.com/mikeng-io/nora/compare/v7.21.53...v7.21.54) (2026-12-15)


### Bug Fixes

* **ci:** GitHub's merge of a stacked PR is not held to the authored commit rule ([6938839](https://github.com/mikeng-io/nora/commit/693883914a16d2ebf65b04382381afade0759849))
* **ci:** GitHub's merge of a stacked PR is not held to the authored commit rule (#1282) ([30d78ef](https://github.com/mikeng-io/nora/commit/30d78ef9bbe7cb46c7d6ba093f958cad54dbcbac))
* **stt:** build llama-server without the prebuilt web UI download ([1e115b0](https://github.com/mikeng-io/nora/commit/1e115b067c8969c2a618b394e0e1b23a1d319c9f))

## [7.21.53](https://github.com/mikeng-io/nora/compare/v7.21.52...v7.21.53) (2026-12-14)


### Bug Fixes

* **discord:** read guild members from the gateway connection, not REST per read ([f2fa790](https://github.com/mikeng-io/nora/commit/f2fa790d58d341d69b33f229f04d5f629a4170a3))

## [7.21.52](https://github.com/mikeng-io/nora/compare/v7.21.51...v7.21.52) (2026-12-11)


### Maintenance

* bring master into the review-certainty branch ([7f51206](https://github.com/mikeng-io/nora/commit/7f51206e99870385bd921652508d1663d5453f2f))

## [7.21.51](https://github.com/mikeng-io/nora/compare/v7.21.50...v7.21.51) (2026-12-11)


### Bug Fixes

* **media:** guard wrapped WAV boundary cap and valid EXIF orientation set ([0fec3a2](https://github.com/mikeng-io/nora/commit/0fec3a26ef435fb6b2a90de619732b57e97822ba))
* **media:** harden Vertex reference processing, size tiers, TTS budget, and secret delivery ([fbda8aa](https://github.com/mikeng-io/nora/commit/fbda8aa5df7be44164f494bd1623dd9313ea3ddf))


### Security

* **deps:** Bump filelock ([4a4c5d2](https://github.com/mikeng-io/nora/commit/4a4c5d2a4e26fe4da3fc933ca9584e13ce5fa23a))
* **deps:** Bump github.com/klauspost/compress ([b96d787](https://github.com/mikeng-io/nora/commit/b96d7875735834379140bc2dfd6703c89a93df9f))
* **deps:** Bump the base-images group across 15 directories with 7 updates ([0d774be](https://github.com/mikeng-io/nora/commit/0d774be93f5154391abc5d510a6903169143b0d8))

## [7.21.50](https://github.com/mikeng-io/nora/compare/v7.21.49...v7.21.50) (2026-12-10)


### Features

* **media:** add Vertex AI image generation, Gemini TTS, and adaptive image skill ([e7674b6](https://github.com/mikeng-io/nora/commit/e7674b61d8ff19cf4197d98c01b1a0573bafc950))


### Bug Fixes

* **config:** register config_google_cloud in import contracts and code map ([bdd5bdd](https://github.com/mikeng-io/nora/commit/bdd5bdd2d65f5cb1624864e0474c0ca540097887))
* **media:** address Vertex review blockers, disclosure guards, and CI baselines ([e74610f](https://github.com/mikeng-io/nora/commit/e74610f15f89d9ac4347777db1fa77125cc3a01b))

## [7.21.49](https://github.com/mikeng-io/nora/compare/v7.21.48...v7.21.49) (2026-12-08)


### Maintenance

* **obs:** move the SigNoz backend to the nora-observability repo ([330426d](https://github.com/mikeng-io/nora/commit/330426d4dd1fe7fa4435a2347c5d0038cd550dd2))
* **obs:** move the backend cutover and alert docs out; ignore non-file drop-ins ([6c38ded](https://github.com/mikeng-io/nora/commit/6c38ded1319c93888dda2f3573247ba36c4ae401))
* **obs:** replace the SigNoz overlay hook with a generic compose.d ([c8dc511](https://github.com/mikeng-io/nora/commit/c8dc511252db48436befe239edaca5aa4eaf8782))

## [7.21.48](https://github.com/mikeng-io/nora/compare/v7.21.47...v7.21.48) (2026-12-08)


### Bug Fixes

* **subject:** fake Signal bridges serve the roster read the client now makes ([a0dc40a](https://github.com/mikeng-io/nora/commit/a0dc40ad544b7d6174a5ded8bca456bf0c3ced64))

## [7.21.47](https://github.com/mikeng-io/nora/compare/v7.21.46...v7.21.47) (2026-12-07)


### Maintenance

* **release:** wait for a green verdict before preparing a patch ([9ea9965](https://github.com/mikeng-io/nora/commit/9ea9965573f33e3355c17aa6d897f127feb40af3))

## [7.21.46](https://github.com/mikeng-io/nora/compare/v7.21.45...v7.21.46) (2026-12-07)


### Bug Fixes

* **ci:** reject fast-class records without fast unit or domain tests ([3b04de1](https://github.com/mikeng-io/nora/commit/3b04de164936d538a7dc6effd99268534c720703))

## [7.21.45](https://github.com/mikeng-io/nora/compare/v7.21.44...v7.21.45) (2026-12-07)


### Bug Fixes

* **ci:** classify tests by their collected node path ([612ffd2](https://github.com/mikeng-io/nora/commit/612ffd2e4001aecfb97e31fd793e0a1bbb0190d5))

## [7.21.44](https://github.com/mikeng-io/nora/compare/v7.21.43...v7.21.44) (2026-12-07)


### Maintenance

* **ci:** remove the cost and mutation-row gates ([7844cc8](https://github.com/mikeng-io/nora/commit/7844cc86a52ee691a4c20dc1d4e9068ef4507014))

## [7.21.43](https://github.com/mikeng-io/nora/compare/v7.21.42...v7.21.43) (2026-12-07)


### Features

* **identity:** evaluate file access from role listings ([4c5ba14](https://github.com/mikeng-io/nora/commit/4c5ba14cfb8abae2572822ef5af5ba10be8b3911))

## [7.21.42](https://github.com/mikeng-io/nora/compare/v7.21.41...v7.21.42) (2026-12-07)


### Maintenance

* **ci:** keep the issue number out of the argument-read comment ([3a9b80c](https://github.com/mikeng-io/nora/commit/3a9b80c4f5226cbc2e321d4860e48d5142c0854e))
* **ci:** record file arguments for three named programs ([86e2fd9](https://github.com/mikeng-io/nora/commit/86e2fd9bcd61c98ec31f9ad7fd9772c686602979))

## [7.21.41](https://github.com/mikeng-io/nora/compare/v7.21.40...v7.21.41) (2026-12-06)


### Bug Fixes

* **ci:** require a margin for repeated test cost violations ([62d448f](https://github.com/mikeng-io/nora/commit/62d448fe60858436f79b5b15afe65ad9fc3418ac))

## [7.21.40](https://github.com/mikeng-io/nora/compare/v7.21.39...v7.21.40) (2026-12-06)


### Maintenance

* **tracing:** shut down exporters before the next test ([4c185af](https://github.com/mikeng-io/nora/commit/4c185af26cea05d9810afd715d7c4ee6acc9bafc))

## [7.21.39](https://github.com/mikeng-io/nora/compare/v7.21.38...v7.21.39) (2026-12-06)


### Features

* **policy:** register resources and retain discovered rooms ([a0d2de3](https://github.com/mikeng-io/nora/commit/a0d2de3fbcac29752207b1b6824f67dc11904fff))


### Bug Fixes

* **policy:** reconcile discovery after an unread registry startup ([358134e](https://github.com/mikeng-io/nora/commit/358134ecbccc679a8472c6dbc745a88a3658a66f))
* **policy:** require a fresh listing before registering a channel ([baa6b27](https://github.com/mikeng-io/nora/commit/baa6b2716c84963900bdd3d8a1b4cac14d3c3524))

## [7.21.38](https://github.com/mikeng-io/nora/compare/v7.21.37...v7.21.38) (2026-12-06)


### Bug Fixes

* **ci:** keep the complete test cost verdict accurate ([f563369](https://github.com/mikeng-io/nora/commit/f563369b9c189d99a2be457a0cb98a6416502f24))

## [7.21.37](https://github.com/mikeng-io/nora/compare/v7.21.36...v7.21.37) (2026-12-06)


### Bug Fixes

* **ci:** count only positional pytest arguments as a row's named files ([61b396b](https://github.com/mikeng-io/nora/commit/61b396b1d8932393a3b61b43a653e74b15f410f7))

## [7.21.36](https://github.com/mikeng-io/nora/compare/v7.21.35...v7.21.36) (2026-12-06)


### Features

* **ci:** run the affected tests of a ready pull request as one acceptance check ([c9f0d25](https://github.com/mikeng-io/nora/commit/c9f0d250935cc06e973362023addd1a16bae4cfc))


### Bug Fixes

* **ci:** keep the shard inventory plugin out of pytest runs a test starts ([9dad704](https://github.com/mikeng-io/nora/commit/9dad704e16962ab542d4a4b622c7f95f5fc255c6))

## [7.21.35](https://github.com/mikeng-io/nora/compare/v7.21.34...v7.21.35) (2026-12-06)


### Features

* **people:** state the access contract once, in the domain ([898974b](https://github.com/mikeng-io/nora/commit/898974badacb47c48bbd565c03f297f3917d6bd1))


### Bug Fixes

* **people:** fail closed on a broken access lineage and an unregistered export ([80483e7](https://github.com/mikeng-io/nora/commit/80483e79250b8fbade81673a9d1a67857692ba4e))

## [7.21.34](https://github.com/mikeng-io/nora/compare/v7.21.33...v7.21.34) (2026-12-06)


### Maintenance

* **design:** close the access model's review gaps ([1cac744](https://github.com/mikeng-io/nora/commit/1cac74466b6b44277640f0612c356cfb4f396fb4))
* **design:** one access model over a resource registry ([a9fbbdb](https://github.com/mikeng-io/nora/commit/a9fbbdb54944e19516edb78a0fdf750399c68199))

## [7.21.33](https://github.com/mikeng-io/nora/compare/v7.21.32...v7.21.33) (2026-12-06)


### Maintenance

* **ci:** record why tests rerun on every change ([79a27d5](https://github.com/mikeng-io/nora/commit/79a27d540b1acbdc57d6c3147bfc110b4f174c59))

## [7.21.32](https://github.com/mikeng-io/nora/compare/v7.21.31...v7.21.32) (2026-12-06)


### Bug Fixes

* **ci:** keep the test record key across release commits ([735a0ca](https://github.com/mikeng-io/nora/commit/735a0ca8b7f69f2d487309b928d9d2292bc1a2a2))

## [7.21.31](https://github.com/mikeng-io/nora/compare/v7.21.30...v7.21.31) (2026-12-06)


### Maintenance

* share pinned Python setup across workflows ([143f531](https://github.com/mikeng-io/nora/commit/143f53117d5781d83e958ed33f1cefb5a8fb1635))

## [7.21.30](https://github.com/mikeng-io/nora/compare/v7.21.29...v7.21.30) (2026-12-06)


### Bug Fixes

* **ci:** carry recorded owners into test threads and submissions ([ae2f04d](https://github.com/mikeng-io/nora/commit/ae2f04d307e62c3c8c5cdb525b1069a42db493ae))
* **ci:** charge listings for changed directory entries ([bc85e58](https://github.com/mikeng-io/nora/commit/bc85e5861bb1d8574273a28a83134bb9769f444f))
* **ci:** count fully deselected files as zero in reports ([9938b90](https://github.com/mikeng-io/nora/commit/9938b903f280067601539255975f807b29cb3634))
* **ci:** record repository reads during pytest execution ([e0a68b1](https://github.com/mikeng-io/nora/commit/e0a68b108a90b5262a8a613650f7c4b976ec3dbb))
* **ci:** reject selection reports with missing test durations ([486cfeb](https://github.com/mikeng-io/nora/commit/486cfeb26749fb4adcf8246a200d5de0797bfbb8))
* **ci:** select tests from recorded repository reads ([bf5e300](https://github.com/mikeng-io/nora/commit/bf5e300daacb97cf774f6ecdbe8cfb4cf8c4b5b8))

## [7.21.29](https://github.com/mikeng-io/nora/compare/v7.21.28...v7.21.29) (2026-12-05)


### Features

* **identity:** install Ory in the Nora release ([97ce301](https://github.com/mikeng-io/nora/commit/97ce3010c781558e3b215110e13ee95a6919be2e))

## [7.21.28](https://github.com/mikeng-io/nora/compare/v7.21.27...v7.21.28) (2026-12-05)


### Maintenance

* **ory:** rename person-owned identity names ([e2f4da7](https://github.com/mikeng-io/nora/commit/e2f4da7d9fd986d69febc49cbff657a444a46cb8))

## [7.21.27](https://github.com/mikeng-io/nora/compare/v7.21.26...v7.21.27) (2026-12-05)


### Features

* **identity:** bootstrap the first managed admin locally ([7aad389](https://github.com/mikeng-io/nora/commit/7aad3896c0b58103731507f3cf4b5baf32b68a62))

## [7.21.26](https://github.com/mikeng-io/nora/compare/v7.21.25...v7.21.26) (2026-12-05)


### Bug Fixes

* **ci:** preserve generated shard fixture capture ([bd0e514](https://github.com/mikeng-io/nora/commit/bd0e5147dd24d68d8769d4404e5f8e4a7933047c))
* **ci:** select fixture consumers from complete-run evidence ([b85ae37](https://github.com/mikeng-io/nora/commit/b85ae37cf52f4d3e8e7b0a1bf5617237b963a33f))

## [7.21.25](https://github.com/mikeng-io/nora/compare/v7.21.24...v7.21.25) (2026-12-05)


### Maintenance

* **infra:** run disposable Postgres in memory and admit three jobs ([40fbe0d](https://github.com/mikeng-io/nora/commit/40fbe0d6cd48a9171a1c674cd97474f94951a44f))

## [7.21.24](https://github.com/mikeng-io/nora/compare/v7.21.23...v7.21.24) (2026-12-05)


### Bug Fixes

* **gate:** keep setup-plan placeholders out of cost capture ([7c1f75a](https://github.com/mikeng-io/nora/commit/7c1f75ab8ed4238e66dd38d45cb2dcfbe703c0f9))

## [7.21.23](https://github.com/mikeng-io/nora/compare/v7.21.22...v7.21.23) (2026-12-05)


### Bug Fixes

* **ci:** skip unnecessary complete history lookups ([962a96b](https://github.com/mikeng-io/nora/commit/962a96b22bd8390c3583b77364b7a5d829d8e49e))

## [7.21.22](https://github.com/mikeng-io/nora/compare/v7.21.21...v7.21.22) (2026-12-05)


### Maintenance

* **selection:** decouple the root conftest imports ([419cbe5](https://github.com/mikeng-io/nora/commit/419cbe543855f41471f42c3665169e6526223ca3))
* Merge branch 'master' into test/root-conftest-decoupling ([1854864](https://github.com/mikeng-io/nora/commit/1854864e09ddc87a27a59896bf835802b7507bfc))

## [7.21.21](https://github.com/mikeng-io/nora/compare/v7.21.20...v7.21.21) (2026-12-05)


### Maintenance

* Merge branch 'master' into test/ledger-sdk-journey-signatures ([2eebaf0](https://github.com/mikeng-io/nora/commit/2eebaf0975a48458f7056acf535263dcd1160cb3))

## [7.21.20](https://github.com/mikeng-io/nora/compare/v7.21.19...v7.21.20) (2026-12-05)


### Bug Fixes

* **conventions:** bound comment checks and carry merge-side text ([d7ec68e](https://github.com/mikeng-io/nora/commit/d7ec68ec8010e70ef1f8960fc79a5098abfd6d8b))
* **conventions:** make comment checks safe on stacked pull requests ([4c5efe4](https://github.com/mikeng-io/nora/commit/4c5efe4fc2c13981727da983cffcf7a3a63a5f61))
* **conventions:** refuse a blank target branch and enforce on a qualified master ([f3ee92b](https://github.com/mikeng-io/nora/commit/f3ee92b4b18a65d4dd51036787306e042178014a))

## [7.21.19](https://github.com/mikeng-io/nora/compare/v7.21.18...v7.21.19) (2026-12-05)


### Bug Fixes

* **release:** admit the reviewed WhatsApp bridge recipe ([d8ce344](https://github.com/mikeng-io/nora/commit/d8ce344e42cd3fd5158bf2a805d6961d97dac6d5))

## [7.21.18](https://github.com/mikeng-io/nora/compare/v7.21.17...v7.21.18) (2026-12-05)


### Features

* **ci:** replay named hosted test failures ([cd660ea](https://github.com/mikeng-io/nora/commit/cd660eadff82574c9d2bc4df246f30e8dd64957e))


### Bug Fixes

* **ci:** bind ledger signatures to their source runs ([a2dea72](https://github.com/mikeng-io/nora/commit/a2dea727bf502f7a9b5d0f04d4a88b967da6221a))
* **ci:** preserve pytest fixture scopes within shards ([945dc25](https://github.com/mikeng-io/nora/commit/945dc2563a3d7255f43f72b02f885d7c7aa4e4ce))
* **ci:** require ledger provenance for master failures ([ea78a7d](https://github.com/mikeng-io/nora/commit/ea78a7d2fdd616930a3c80fce7b2cd7998268414))

## [7.21.17](https://github.com/mikeng-io/nora/compare/v7.21.16...v7.21.17) (2026-12-05)


### Bug Fixes

* **ci:** retain imported fixtures and migration readers ([37d0296](https://github.com/mikeng-io/nora/commit/37d0296f17bd0d1be00e614ccf11aaf1c01c69af))
* **ci:** scope affected tests by helper and fixture dependencies ([d4ea74a](https://github.com/mikeng-io/nora/commit/d4ea74a20ef12f1f717ef8e95542aaa433ab6338))

## [7.21.16](https://github.com/mikeng-io/nora/compare/v7.21.15...v7.21.16) (2026-12-05)


### Maintenance

* verify complete backend failures against a known-red ledger ([3a318d7](https://github.com/mikeng-io/nora/commit/3a318d751f4495e4351530e55acb9654bb45a7bb))

## [7.21.15](https://github.com/mikeng-io/nora/compare/v7.21.14...v7.21.15) (2026-12-05)


### Maintenance

* Merge branch 'master' into security/deps-tar-ws-python-pin ([b451432](https://github.com/mikeng-io/nora/commit/b4514328ed450670bbf3e0bd553901811645021c))
* Merge branch 'master' into security/deps-tar-ws-python-pin ([c5d2230](https://github.com/mikeng-io/nora/commit/c5d2230fe2ad715c1be903dda63bfd076ce975b4))
* Merge branch 'master' into security/deps-tar-ws-python-pin ([a66c540](https://github.com/mikeng-io/nora/commit/a66c540c2f129ec1d268cf7086dcdda6ec4c5b02))

## [7.21.14](https://github.com/mikeng-io/nora/compare/v7.21.13...v7.21.14) (2026-12-04)


### Security

* **deps:** Bump the npm-security group across 3 directories with 2 updates ([758f4ca](https://github.com/mikeng-io/nora/commit/758f4ca878ead0e02f27293f98d8ae9c4526c530))

## [7.21.13](https://github.com/mikeng-io/nora/compare/v7.21.12...v7.21.13) (2026-12-04)


### Security

* **deps:** Bump the npm-security group across 3 directories with 1 update ([33fbcac](https://github.com/mikeng-io/nora/commit/33fbcac41beb5c9865b3cb3c9af82440a3fa6c24))

## [7.21.12](https://github.com/mikeng-io/nora/compare/v7.21.11...v7.21.12) (2026-12-02)


### Bug Fixes

* **whatsapp:** back off repeated socket closes ([22a71ea](https://github.com/mikeng-io/nora/commit/22a71eabc7b9afa69938e3197d430db2739243ab))
* **whatsapp:** report the bundled fallback version ([4ec1f56](https://github.com/mikeng-io/nora/commit/4ec1f56243f6b56332c26c30a84ceffcc68896b1))

## [7.21.11](https://github.com/mikeng-io/nora/compare/v7.21.10...v7.21.11) (2026-12-01)


### Bug Fixes

* **media:** recover original photos outside the chat window ([eac1d79](https://github.com/mikeng-io/nora/commit/eac1d798304fca8841f83fa6ad7337f6d662b977))
* **media:** resolve known photo references in busy chats ([96979f0](https://github.com/mikeng-io/nora/commit/96979f052d0aba71295d140cdd28e121e5c1b127))

## [7.21.10](https://github.com/mikeng-io/nora/compare/v7.21.9...v7.21.10) (2026-11-29)


### Maintenance

* treat the interpreter pin as environment, not release scope ([95fb2f6](https://github.com/mikeng-io/nora/commit/95fb2f6693ddc23f11eaabe0791f21b9dc4f9727))

## [7.21.9](https://github.com/mikeng-io/nora/compare/v7.21.8...v7.21.9) (2026-11-27)


### Bug Fixes

* **whatsapp:** give each roster member every id form the session knows ([df3a0bc](https://github.com/mikeng-io/nora/commit/df3a0bc926c3ff197444f56662ac462755519694))
* **whatsapp:** prefer a participant's explicit ids over the session map ([2820bbf](https://github.com/mikeng-io/nora/commit/2820bbf9e9057f5bc869af3d9a115c89fd8b3427))
* **whatsapp:** read group rosters from the bridge ([c1cae02](https://github.com/mikeng-io/nora/commit/c1cae029ca4a4be25c53ccf786f83b6b6b0eece1))

## [7.21.8](https://github.com/mikeng-io/nora/compare/v7.21.7...v7.21.8) (2026-11-27)


### Bug Fixes

* **signal:** check every present roster id field, allowing null ([4b8cd3a](https://github.com/mikeng-io/nora/commit/4b8cd3a233c1e01d3d8f418d445229698bc08ef9))
* **signal:** read the group roster from the bridge's real route ([5d86bfc](https://github.com/mikeng-io/nora/commit/5d86bfccc23dd66e55fcb2b4165a47a3b5b49c43))
* **signal:** refuse a roster whose member ids are not strings ([ede5edc](https://github.com/mikeng-io/nora/commit/ede5edc81885263ae5a95c84deb08a522b924bcd))

## [7.21.7](https://github.com/mikeng-io/nora/compare/v7.21.6...v7.21.7) (2026-11-27)


### Features

* **whatsapp-bridge:** draw the pairing QR in the terminal and pair beside the live bridge ([5d718c8](https://github.com/mikeng-io/nora/commit/5d718c8fd37a36763e2d57c0f8a5053a45a65b5a))


### Bug Fixes

* **compute:** deliver jobs that finish together in one room as one message ([f99f322](https://github.com/mikeng-io/nora/commit/f99f3223758d008525dc241d562fb8a4bb52b6d9))
* **compute:** one failing row no longer strands the jobs delivered with it ([34d1e27](https://github.com/mikeng-io/nora/commit/34d1e272f64fbbcc5c563cc53f451e5acdca04e8))
* **computer:** a registry that lists but cannot be opened, or has an invalid path, degrades ([640b667](https://github.com/mikeng-io/nora/commit/640b6679ae8a8f39cb82792250efeaa534a8ca0d))
* **computer:** an unreadable scoped registry degrades instead of aborting startup ([8b8fdd6](https://github.com/mikeng-io/nora/commit/8b8fdd624a49968402478ac3c3f65031ab23a5c9))
* **computer:** say so when the scoped registry mount is absent ([6ef85c6](https://github.com/mikeng-io/nora/commit/6ef85c6bed9c3ae006b5ee70131e3e14892e5060))
* **whatsapp-bridge:** pair by QR only, drop the phone-number pairing code ([4a11880](https://github.com/mikeng-io/nora/commit/4a1188043d7a98762f0e6c7c2b427206ceef523f))
* **whatsapp-bridge:** pair with the container log driver off so the QR is not logged ([cfdf7bd](https://github.com/mikeng-io/nora/commit/cfdf7bd432fccf970a30639939e8b3b95663da68))

## [7.21.6](https://github.com/mikeng-io/nora/compare/v7.21.5...v7.21.6) (2026-11-27)


### Maintenance

* Merge branch 'master' into dependabot/github_actions/github-actions-b95ca1c55f ([2413d43](https://github.com/mikeng-io/nora/commit/2413d43a9a2ba8c41e5213fdf43c5d6f2866e603))
* Merge branch 'master' into dependabot/github_actions/github-actions-b95ca1c55f ([f52dabe](https://github.com/mikeng-io/nora/commit/f52dabe9647cdef8ad54ca3ade87feabd0794600))

## [7.21.5](https://github.com/mikeng-io/nora/compare/v7.21.4...v7.21.5) (2026-11-27)


### Security

* **deps:** Bump the base-images group across 3 directories with 3 updates ([9fa12f7](https://github.com/mikeng-io/nora/commit/9fa12f778b7d132838435e76e7c2094e1c1ea050))

## [7.21.4](https://github.com/mikeng-io/nora/compare/v7.21.3...v7.21.4) (2026-11-27)


### Features

* **ci:** every PR lists each builder and reviewer with its environment, agent and model ([2e1a054](https://github.com/mikeng-io/nora/commit/2e1a054188a4a840dcb1194fbe48e39162b9ef72))
* **docs:** every document has a class, one owner per fact, and a gate that checks it ([f6edd38](https://github.com/mikeng-io/nora/commit/f6edd38d0c8c22d51d9257a8e24222e2d565dc06))
* **hooks:** every commit names its environment, agent and model ([a4246e8](https://github.com/mikeng-io/nora/commit/a4246e8d8376bd0d0c09cab45697e0d4c83b233b))


### Bug Fixes

* **design:** close the Neon review's findings on the integrated design ([9010aa6](https://github.com/mikeng-io/nora/commit/9010aa6ac1d44649066c053a125eeb2c9f4089d1))
* **design:** point two citations at the sections that own them ([4ba1c1d](https://github.com/mikeng-io/nora/commit/4ba1c1d38c321722917c427b47c417aa2fc7277d))
* **docs:** close the Neon review's findings on the derived documents ([4a573ee](https://github.com/mikeng-io/nora/commit/4a573eeb0ca5b3826349a641fb5b9be990e6f315))
* **docs:** close the Neon review's findings on the move ([cf4d89f](https://github.com/mikeng-io/nora/commit/cf4d89fc66f561a035a14cf5894cb0afa3dc66fe))
* **docs:** hold only bundle files to the 300-line design budget ([d971caa](https://github.com/mikeng-io/nora/commit/d971caa8882623dc909eb5a42985307c6eb3062f))
* **docs:** leave Dockerfile comments on their old design paths ([b6ed04d](https://github.com/mikeng-io/nora/commit/b6ed04d00a6dbb16be74bbe1cefb63c062115fb6))
* **docs:** read trailers with git's own parser and bound document links to the repository ([c656855](https://github.com/mikeng-io/nora/commit/c65685565d317129d149c23e152bf82811bf994e))
* **docs:** the document gate and provenance checks close the review's bypasses ([f7c57a0](https://github.com/mikeng-io/nora/commit/f7c57a0afab73bffa678a26f49feff8549a7f1c3))


### Changes

* **agents:** gate a split's scope on its parent's Done-when ([92bbc61](https://github.com/mikeng-io/nora/commit/92bbc617081ecd907638241832aaee6604917d2c))
* **design:** integrate the four U3 lanes into one design ([128173f](https://github.com/mikeng-io/nora/commit/128173fde290f310ff164126a257920110b96d73))
* **design:** make design/ one design, and gate the two markers that drifted ([7187c9a](https://github.com/mikeng-io/nora/commit/7187c9ab82d555f3adaf4c9f46cfb13496fa7bea))
* **design:** the anchor owns cognition alone, with no coexisting legacy bundles ([f92e02c](https://github.com/mikeng-io/nora/commit/f92e02c75afcf41ab663ef2609c07572c4fe7e0f))
* **design:** the decision index becomes one line per rule that holds ([e988348](https://github.com/mikeng-io/nora/commit/e9883486747b159aec51b65be1e2161a9a0e1bfc))
* **design:** the legacy bundles leave, and the anchor states what only they said ([cffe2c7](https://github.com/mikeng-io/nora/commit/cffe2c71029f0b7e7a72d39fdc42f80c84f86c23))
* **design:** write the media, appearance, security, obs and web bundles ([6d26982](https://github.com/mikeng-io/nora/commit/6d269820d7dbbe76cc960100fcb13153e08f3fc1))
* **design:** write the people, agenda, voice, presence and location bundles ([2449445](https://github.com/mikeng-io/nora/commit/2449445c756c25aca1f6f18366565c473bb3da99))
* **docs:** an exact move is not new content, so the document check skips it ([5c5a3f0](https://github.com/mikeng-io/nora/commit/5c5a3f0a0c392ba7dd80169c54609901ac9c0a12))
* **docs:** check only the documents a change touches ([b651821](https://github.com/mikeng-io/nora/commit/b6518213289c2fe9d27d9901a1d7de9a4b5dec64))
* **docs:** the docs map, the bundle map and the glossary are generated from frontmatter ([3a7c2ed](https://github.com/mikeng-io/nora/commit/3a7c2eddd9f2b7897587cebfd4bad3372d65c667))

## [7.21.3](https://github.com/mikeng-io/nora/compare/v7.21.2...v7.21.3) (2026-11-23)


### Bug Fixes

* **platform:** gate the managed Signal link challenge on liveness, harden the verifier read ([d8b5756](https://github.com/mikeng-io/nora/commit/d8b57565897fae9eb90087f47b6e228c76558e4d))
* **platform:** one platform's identity failure degrades that platform, not Nora ([6ed48f2](https://github.com/mikeng-io/nora/commit/6ed48f2eefec891d46b46511be7147c45a51042e))

## [7.21.2](https://github.com/mikeng-io/nora/compare/v7.21.1...v7.21.2) (2026-11-23)


### Features

* **image-gen:** add the metered OpenAI platform API image lane ([fb6c658](https://github.com/mikeng-io/nora/commit/fb6c658ad0bd3b9e34aea7809e21ff165301f7b0))
* **image-gen:** make looping GIFs on GPT Image models that animate ([07bce28](https://github.com/mikeng-io/nora/commit/07bce28618d8e0f656c33dd6ee161822f6f1d2bd))


### Bug Fixes

* **image-gen:** a GIF cap is 0 or 2..16, and the skill says when to make a GIF ([2051d76](https://github.com/mikeng-io/nora/commit/2051d76d0fe55e00fb49193889a225bc1406269d))
* **image-gen:** billing refusals are quota, and the spend cap is an enforced hard limit ([7bfae64](https://github.com/mikeng-io/nora/commit/7bfae64a00085ebbee9ed84c306f2ba794e78e8e))

## [7.21.1](https://github.com/mikeng-io/nora/compare/v7.21.0...v7.21.1) (2026-11-22)


### Bug Fixes

* **release:** link a breaking change to its commit instead of copying its footer ([f606b20](https://github.com/mikeng-io/nora/commit/f606b2059b581d0655784d7ee9e5371cb5656ba9))
* **release:** say what the host must do, and update every release passage ([8f6532d](https://github.com/mikeng-io/nora/commit/8f6532dda19b2a1810161b261f20887bfc29c21f))

## [7.21.0](https://github.com/mikeng-io/nora/compare/v7.20.7...v7.21.0) (2026-11-22)


### ⚠ BREAKING CHANGES

* move the public site and her art out of this repository (ADR 0039) ([c103ace](https://github.com/mikeng-io/nora/commit/c103ace4011fe9fb125f396e28f46b8e9a68ad34))


### Features

* move the public site and her art out of this repository (ADR 0039) ([c103ace](https://github.com/mikeng-io/nora/commit/c103ace4011fe9fb125f396e28f46b8e9a68ad34))


### Bug Fixes

* **agents:** ground unknown triage, end evidence-only goals, gate reruns on both budgets ([dd471ba](https://github.com/mikeng-io/nora/commit/dd471bad7056eb87e047eb27e47daf673225ca67))
* **ci:** publish PR content as one completed check run ([0b559dd](https://github.com/mikeng-io/nora/commit/0b559dd318123a8849dfd2f8e42f5ee8b50c7a07))
* accept pre-split releases for rollback and keep copies of her art honest ([daf7dec](https://github.com/mikeng-io/nora/commit/daf7dec292a98950fc20e1484551e6822d41d66c))

## [7.20.7](https://github.com/mikeng-io/nora/compare/v7.20.6...v7.20.7) (2026-11-21)


### Maintenance

* **assets:** say the favicons come from the emblem, not her portrait ([422cfd5](https://github.com/mikeng-io/nora/commit/422cfd57bcb10b784ae6798fabc0f18549d1ca5a))

## [7.20.6](https://github.com/mikeng-io/nora/compare/v7.20.5...v7.20.6) (2026-11-21)


### Features

* **assets:** make the clasp emblem Nora's canonical mark ([d1dd5e4](https://github.com/mikeng-io/nora/commit/d1dd5e46aa46659c6482aa5a39c21eb406686d83))


### Bug Fixes

* **app:** show the emblem beside the portal wordmark and refresh cached icons ([732d341](https://github.com/mikeng-io/nora/commit/732d341186d1eb455a6f21a7af4777b078978a38))

## [7.20.5](https://github.com/mikeng-io/nora/compare/v7.20.4...v7.20.5) (2026-11-21)


### Features

* **site:** tell the landing page as a journey up the mountain, with Nora alive in it ([2749470](https://github.com/mikeng-io/nora/commit/2749470a307b98ef671535a0e35bfac7bbf710fc))


### Bug Fixes

* **site:** answer the review of the landing journey, and give Nora's site the clasp emblem ([729877e](https://github.com/mikeng-io/nora/commit/729877e32c853e81c7a3508098b95accbe1ec8bf))
* **site:** keep the circle labels under the story's words ([0f9961e](https://github.com/mikeng-io/nora/commit/0f9961eafba1ac7300c8078e2af7333010926bc5))
* **site:** one release for every stage failure, a scrollable chat, phone-safe labels ([ed295cb](https://github.com/mikeng-io/nora/commit/ed295cb409ae878ced7ef76c7b5bc34c39556360))
* **site:** open on the hero, label the circles, and make take two a real map ([82ef845](https://github.com/mikeng-io/nora/commit/82ef84556648e6ecd3793092bb7c7541101cb327))
* **site:** own the rig before it loads and release a stage that cannot start ([dfac8ee](https://github.com/mikeng-io/nora/commit/dfac8ee6b0fc274415858797679d8b73ac952c18))
* **site:** readable words over every scene, a bigger Nora, and the re-check's repairs ([e0d3219](https://github.com/mikeng-io/nora/commit/e0d3219e4b50e14492f384d062e5e73e215e2ec8))

## [7.20.4](https://github.com/mikeng-io/nora/compare/v7.20.3...v7.20.4) (2026-11-21)


### Bug Fixes

* **identity:** read the register path's unique violation by SQLSTATE too ([83dc27f](https://github.com/mikeng-io/nora/commit/83dc27f56a4bd2092e224ce2da6d6f26f8f13479))
* **identity:** translate concurrent identifier collisions by SQLSTATE ([4d0939a](https://github.com/mikeng-io/nora/commit/4d0939a9a0b96082c7cbc9fde9416048909773ae))

## [7.20.3](https://github.com/mikeng-io/nora/compare/v7.20.2...v7.20.3) (2026-11-20)


### Security

* **site:** refresh the reviewed site recipe hash after bringing master in ([5a2dd2f](https://github.com/mikeng-io/nora/commit/5a2dd2fb4f85ef42936f5eb34216816d4d911989))
* **site:** serve the public site from a Caddy built with the Go certificate-trust fix ([5589dc9](https://github.com/mikeng-io/nora/commit/5589dc9e7d1b9c1dd8ad85ed45302e4e6daa2304))

## [7.20.2](https://github.com/mikeng-io/nora/compare/v7.20.1...v7.20.2) (2026-11-20)


### Security

* **deps:** bump the base-images group across 1 directory with 2 updates ([90507bb](https://github.com/mikeng-io/nora/commit/90507bbefb34f5df0cde64d634af7fbda0c0254e))

## [7.20.1](https://github.com/mikeng-io/nora/compare/v7.20.0...v7.20.1) (2026-11-20)


### Security

* **deps:** bump go.opentelemetry.io/otel/sdk ([faba75a](https://github.com/mikeng-io/nora/commit/faba75aa569f187d5920653448798fccd62775d1))

## [7.20.0](https://github.com/mikeng-io/nora/compare/v7.19.17...v7.20.0) (2026-11-19)


### Features

* **computer:** let web_browse submit search forms and type into any offered field ([746c5cd](https://github.com/mikeng-io/nora/commit/746c5cd7441950736a757fb39732a4561361c55c))
* **computer:** replace the per-click browse agent with the indexed-action web_browse tool ([09f77f5](https://github.com/mikeng-io/nora/commit/09f77f5de3276bff66e74378a195d5316a1b1a64))
* **computer:** retrieve public web evidence with a bounded browser loop ([0239800](https://github.com/mikeng-io/nora/commit/023980053c36b6e5664e9c00d47683acc06a4609))


### Bug Fixes

* **browser:** account for web browse in acceptance contracts ([3d949cc](https://github.com/mikeng-io/nora/commit/3d949cc9b9efaf3e7518d34cfae202c1da3c8620))
* **computer:** keep a cut-off web_browse from reading as nothing found and show its model what it already did ([4d1abdd](https://github.com/mikeng-io/nora/commit/4d1abdd517888610ed6d346f975f8c97f88564d4))
* **computer:** remove what still named the deleted browse agent ([11b0678](https://github.com/mikeng-io/nora/commit/11b0678faf00efb1a781c50b7b876a145b683288))
* **computer:** report every cut-off web_browse run as unavailable, declare its side effects unknown, name its tool in the task note ([4ddaff2](https://github.com/mikeng-io/nora/commit/4ddaff2c84a63c9cf1fc4791f2194d74e120b41e))

## [7.19.17](https://github.com/mikeng-io/nora/compare/v7.19.16...v7.19.17) (2026-11-19)


### Maintenance

* origin/master into native-stack-commands, the #826 lessons loop and the #825 wiki retirement ([6a47ad7](https://github.com/mikeng-io/nora/commit/6a47ad7125bba56e5e6ed903753f0102538f0747))
* origin/master into native-stack-commands, the v7.19.16 release metadata ([8c99f31](https://github.com/mikeng-io/nora/commit/8c99f31eda8e88447b288e511011a5c2071ffeed))

## [7.19.16](https://github.com/mikeng-io/nora/compare/v7.19.15...v7.19.16) (2026-11-19)


### Maintenance

* make nora-land and nora-dispatch write lessons where the lifecycle does ([ae53a6f](https://github.com/mikeng-io/nora/commit/ae53a6f4e21193a6fb61ee1d343a20243bd02db1))

## [7.19.15](https://github.com/mikeng-io/nora/compare/v7.19.14...v7.19.15) (2026-11-19)


### Changes

* **site:** retire the OpenWiki wiki and redirect /wiki to the homepage ([2959279](https://github.com/mikeng-io/nora/commit/2959279cac76a25726901aca08a0a88cb99c91c9))

## [7.19.14](https://github.com/mikeng-io/nora/compare/v7.19.13...v7.19.14) (2026-11-19)


### Bug Fixes

* **architecture:** restore the comment, metric, store and guide checks ([781c2bb](https://github.com/mikeng-io/nora/commit/781c2bb4f8479804e6d55fa12dbc69175c230c81))
* **ci:** equip manual acceptance for the managed portal browser ([2728906](https://github.com/mikeng-io/nora/commit/272890684dc507fd5bebeb5f22fa60145e8f2b55))
* **deploy:** pass the presence directory key to Nora ([706781b](https://github.com/mikeng-io/nora/commit/706781bb522c1a6a2dca2771f75a8ca69268a449))
* **evals:** align journey worlds and harness fixtures with the current protocol ([756ddfd](https://github.com/mikeng-io/nora/commit/756ddfdb6f2c066df56bef37bb7ac4bdf65d577d))
* **evals:** allocate journey metrics ports at bind time ([b314f52](https://github.com/mikeng-io/nora/commit/b314f52f6c9407af7abc000d3ab21b2ac61c6973))
* **evals:** keep the teardown caller out of the leak sweep ([bc16f6d](https://github.com/mikeng-io/nora/commit/bc16f6d1d5f21f9eac56888c8e5630bc5447499c))
* **evals:** seed journey stimuli before starting the scheduler ([59edc4e](https://github.com/mikeng-io/nora/commit/59edc4e21f516c8fa2c95d18c989746d96c129a4))
* **heartbeat:** restore the unit-wide proactive delivery recheck ([6bfc7f0](https://github.com/mikeng-io/nora/commit/6bfc7f03ad55e93386bc1a34c4ff8ccd98f65a4b))
* **privacy:** build every social reader through the opt-out helper ([8819384](https://github.com/mikeng-io/nora/commit/881938438bc891de6bc7cd860476e1f1b2d63613))

## [7.19.13](https://github.com/mikeng-io/nora/compare/v7.19.12...v7.19.13) (2026-11-19)


### Maintenance

* **architecture:** reshrink the log-marker baseline to the current tree ([d3e2f34](https://github.com/mikeng-io/nora/commit/d3e2f34ea6b8ce530711f8bdc97218019c9e420d))
* **architecture:** scope the causal_protocol exemption to its reader site ([fad1c30](https://github.com/mikeng-io/nora/commit/fad1c30cd069d15e7a20f05073cfd6ea908e0c63))
* **contracts:** drop the 170s wall-clock wrapping the fast baseline ([82338ea](https://github.com/mikeng-io/nora/commit/82338ea1359446209e5f4a222bbc57515293ae35))

## [7.19.12](https://github.com/mikeng-io/nora/compare/v7.19.11...v7.19.12) (2026-11-18)


### Maintenance

* **ory:** split the managed-identity gate into two parallel jobs ([13c4359](https://github.com/mikeng-io/nora/commit/13c435978ccebae42f5a1366b9a500d836693f7e))

## [7.19.11](https://github.com/mikeng-io/nora/compare/v7.19.10...v7.19.11) (2026-11-18)


### Maintenance

* origin/master into feat/watch-source-reference, managed identity and release 7.19.10 ([8c968a3](https://github.com/mikeng-io/nora/commit/8c968a37d9ae38cbfeeacbf903c63c9f62beb6e2))

## [7.19.10](https://github.com/mikeng-io/nora/compare/v7.19.9...v7.19.10) (2026-11-18)


### Features

* **identity:** admit validated file mappings into an empty managed target ([75f6aae](https://github.com/mikeng-io/nora/commit/75f6aae3e21d62b48ab7273630897c9751d38d69))
* **identity:** authenticate and scope private provisioning requests ([178f729](https://github.com/mikeng-io/nora/commit/178f729f9fee5c0b3ca010e6e78b9a518539f7a1))
* **identity:** authenticate managed portal sessions against exact account bindings ([1f0ec15](https://github.com/mikeng-io/nora/commit/1f0ec157c1000f034d5dc07d693c014762c47054))
* **identity:** authenticate portal data requests with retained account bindings ([deefff0](https://github.com/mikeng-io/nora/commit/deefff01997324ba271c0e9edb7211c22e8a4404))
* **identity:** authorize human management through the shared private API ([3d8abbd](https://github.com/mikeng-io/nora/commit/3d8abbd7fd3a806fc46e4ab2de03322369b903c3))
* **identity:** bind bilateral consent to an immutable link request ([17b2c1a](https://github.com/mikeng-io/nora/commit/17b2c1af5d29d236db3f87e711a4097054cad887))
* **identity:** bind managed OTP login to the delivered account revision ([6ae7887](https://github.com/mikeng-io/nora/commit/6ae7887cd03c4b3173d22c228a253ebebda923a9))
* **identity:** decode management requests under verified actors ([87b9519](https://github.com/mikeng-io/nora/commit/87b9519d0a0e14be7c611ed99b496f9e9a4ed382))
* **identity:** export managed authority into a validated file pair ([50b39f1](https://github.com/mikeng-io/nora/commit/50b39f197d92e503a0f753686fae6ed0e8006861))
* **identity:** expose session-bound holder portal routes ([9f1f397](https://github.com/mikeng-io/nora/commit/9f1f3976d566f91209476702a47c55a64f55a4b4))
* **identity:** holder-facing account linking views ([d5a979f](https://github.com/mikeng-io/nora/commit/d5a979f1df80230d1badc0008f080fc3fb1cf733))
* **identity:** integrate sender group enrichment across bridge ingress ([845513d](https://github.com/mikeng-io/nora/commit/845513d3b9493dfa083619500e92904f45d6d82a))
* **identity:** let managed holders rename their canonical display name ([56723fc](https://github.com/mikeng-io/nora/commit/56723fcd5714455a7b5586e9363fcac6a9b712dd))
* **identity:** link accounts through holder-authenticated bilateral consent ([2c6aafe](https://github.com/mikeng-io/nora/commit/2c6aafe5c503e5fa13cc019a5e7fd0bc16f449f3))
* **identity:** managed Ory backend for person binding and scoped grants ([23703d4](https://github.com/mikeng-io/nora/commit/23703d4bfceb5592e1868313ec3cbfb22c837900))
* **identity:** onboard managed people from approved platform collections ([26c4bde](https://github.com/mikeng-io/nora/commit/26c4bde43235bae632a8abfd1308c95c7fc60b43))
* **identity:** paginate Discord rosters without publishing partial reads ([a171be8](https://github.com/mikeng-io/nora/commit/a171be81463c1746244849866a95d80cbb9249ba))
* **identity:** parse private Signal link decisions from transport senders ([0405a22](https://github.com/mikeng-io/nora/commit/0405a2264ef0597d1c82cdd3f5643236ec6f7664))
* **identity:** persist and serialize bilateral link decisions ([f9fddb5](https://github.com/mikeng-io/nora/commit/f9fddb5bef756967cdb9be09e6ac3f4a6d1aae1b))
* **identity:** provision complete rosters through the private management API ([4df999d](https://github.com/mikeng-io/nora/commit/4df999d8f76434ad3a72e785c5d25bd665ba27fa))
* **identity:** publish bilateral account links into canonical people ([53e3608](https://github.com/mikeng-io/nora/commit/53e36088653619fcfa39114842827a3aa7589852))
* **identity:** request-bound provider consent for link decisions ([246a0d8](https://github.com/mikeng-io/nora/commit/246a0d80e3a513a751eada5ac3d59cc20af6b12d))
* **identity:** resolve current managed identities through the private API ([d4acc2c](https://github.com/mikeng-io/nora/commit/d4acc2c7aca43e951643337ee1875968db5b7042))
* **identity:** route identity and permission reads through the selected backend ([c938ace](https://github.com/mikeng-io/nora/commit/c938ace31cce29e9e749663da69bffc62465d434))
* **identity:** scope portal data to current managed room permissions ([88ebacb](https://github.com/mikeng-io/nora/commit/88ebacb99f96a35b2eab17eb3502add1015be1f2))
* **identity:** serialize managed writes and persist publication holds ([bfc8e82](https://github.com/mikeng-io/nora/commit/bfc8e824a4a8e7f6269bb851616e1010aa30556a))
* **identity:** verify Telegram OAuth identity proofs ([2ef9c96](https://github.com/mikeng-io/nora/commit/2ef9c968e03e84439811000d370b16d11d3b8b22))
* **identity:** wire private provisioning and migrated link persistence ([bf0a950](https://github.com/mikeng-io/nora/commit/bf0a95041aa377b017dba8ec8809c2a932a20739))
* **managed:** scoped operator nicknames and the explicit-scope read ([82cc895](https://github.com/mikeng-io/nora/commit/82cc895fe4a8ae3c42c258dbd18ee542c95078b1))
* **people:** authenticated in-room registration and membership ([a43f6a9](https://github.com/mikeng-io/nora/commit/a43f6a95c5ea914db5cdf5918bfc82ccfd020683))


### Bug Fixes

* **authority:** refuse operator self-promotion through delegation ([99e1255](https://github.com/mikeng-io/nora/commit/99e1255a84766647a91cdbd6e28236d162f101f2))
* **ci:** validate managed journeys with complete database resets ([8659223](https://github.com/mikeng-io/nora/commit/865922336fa613bedecd8767c9858a0a7808ad51))
* **engagement:** room commands release their slot and bridge as command work ([2fefbb0](https://github.com/mikeng-io/nora/commit/2fefbb03e19e590e133643635b5caff4fe280316))
* **identity:** admit roster observations by producer time at the shared boundary ([e1a5550](https://github.com/mikeng-io/nora/commit/e1a5550dc1a6579568d6d1dd529ce333308df5b2))
* **identity:** bind Signal consent to nested daemon account provenance ([b9eda22](https://github.com/mikeng-io/nora/commit/b9eda2232d34a5f96dad01f499913cfa24a8ab56))
* **identity:** bind and consume holder consent display results ([69a2072](https://github.com/mikeng-io/nora/commit/69a2072bc7b441b920b65c83204bde38895c1516))
* **identity:** bind background profile inputs to selected identity state ([16d20b7](https://github.com/mikeng-io/nora/commit/16d20b784142027b4996a82cd16523a0392968ab))
* **identity:** bind equal-time rosters to their accepted operation ([e229177](https://github.com/mikeng-io/nora/commit/e2291779b131d43b4731996ae6bd8c8d483bd8dc))
* **identity:** bind failure recovery to the complete journaled effect ([91912ec](https://github.com/mikeng-io/nora/commit/91912ec894aa7760a412a5c3fa3a6a5a3284ae85))
* **identity:** bind owned recovery and share admission contracts ([d26cc4f](https://github.com/mikeng-io/nora/commit/d26cc4feb2e7e6f397f564f81744e321bfa61b36))
* **identity:** bind profile updates to concrete scoped values ([2c317e6](https://github.com/mikeng-io/nora/commit/2c317e682f9088ec9d7f8202850b27343f5ebe4b))
* **identity:** bind provider consent to its authorization flow ([c8985bd](https://github.com/mikeng-io/nora/commit/c8985bd1a71f4ad799d73bdb1467ddbae9ee3816))
* **identity:** bind scoped profile effects to current authority and person ([05483ac](https://github.com/mikeng-io/nora/commit/05483ac4220370506cc7473121ece1743775fcae))
* **identity:** bound admission command outcomes and assess the target honestly ([9d39f29](https://github.com/mikeng-io/nora/commit/9d39f29bbd7394e0a2b08a3c3df3513de0204b80))
* **identity:** bound admission receipts and require explicit absence ([791f135](https://github.com/mikeng-io/nora/commit/791f135e5e1a45f99d04f3cc353fa450e7fbf11e))
* **identity:** bound private-name source validation ([df9c833](https://github.com/mikeng-io/nora/commit/df9c8338ec42c8d00b75dd54bb6ef5948a6c4a3d))
* **identity:** check canonical permissions for retired subjects ([4732db2](https://github.com/mikeng-io/nora/commit/4732db28226a35f780bedd63ba63ab45aeb80a2f))
* **identity:** classify roster conflicts and align binding store contracts ([259034f](https://github.com/mikeng-io/nora/commit/259034f4c67413f4741d0559e073a177a45e0783))
* **identity:** clean export files after write and flush failures ([94bf8c9](https://github.com/mikeng-io/nora/commit/94bf8c92cd139a53c2d72a1e1130c8fe9f9f4935))
* **identity:** commit admission publication and completion atomically ([7f8a763](https://github.com/mikeng-io/nora/commit/7f8a76364ec8f4fa148ebb5660e9f4ca07a075ab))
* **identity:** connect private current circles to scoped location reads ([8b2c99d](https://github.com/mikeng-io/nora/commit/8b2c99dd81b7e2c4fdec1744e2e2018fbb84da83))
* **identity:** defer self-profile authority reads until needed ([cbc71af](https://github.com/mikeng-io/nora/commit/cbc71af473e296fc7523b9cea136aae15448deab))
* **identity:** deliver one-time codes to the exact requested account ([8dcb446](https://github.com/mikeng-io/nora/commit/8dcb44650da073e184a15bc919725d7f74d27e39))
* **identity:** derive memory opt-outs from the managed room roster ([5b78d08](https://github.com/mikeng-io/nora/commit/5b78d08af52abbafa90d3ed7995e0eaaa6984301))
* **identity:** enrich a resolved sender through its provable group ([2ef43fe](https://github.com/mikeng-io/nora/commit/2ef43fe494dea8fc5d99a6e6a649aa372cab199c))
* **identity:** enrich grouped account observations onto one exact account ([959df66](https://github.com/mikeng-io/nora/commit/959df66901b185793e5886ae9f04efaea88231b8))
* **identity:** enumerate managed identities for background profiles ([cf2a744](https://github.com/mikeng-io/nora/commit/cf2a7445d2ac58ab3574272e57b486fbca779b77))
* **identity:** fail-closed managed-to-file export ([0c6847b](https://github.com/mikeng-io/nora/commit/0c6847ba9fbfaacce36403a9d56ee2844b764b42))
* **identity:** give descriptive views composition ownership ([df2b013](https://github.com/mikeng-io/nora/commit/df2b013c134aba15267fe911bb5ea48ddf1232f2))
* **identity:** hold export authority through atomic completion publication ([bae007d](https://github.com/mikeng-io/nora/commit/bae007d260cfa5ee6f46ae385324e79972caeca1))
* **identity:** inspect complete authority shapes before file export ([4eb8077](https://github.com/mikeng-io/nora/commit/4eb8077adfda7919c6d0298ad0fea2a156f7403e))
* **identity:** inspect default workspace during file admission ([5e09c54](https://github.com/mikeng-io/nora/commit/5e09c5484c768354ae65ff5a8975fd5ee5a875d7))
* **identity:** integrate admission authority equivalence repair ([f21973e](https://github.com/mikeng-io/nora/commit/f21973e39c5463f8c1ad1477910e198bab30a648))
* **identity:** integrate admission owned identity recovery ([2902b95](https://github.com/mikeng-io/nora/commit/2902b955a2eb523940e75858a818ce7999c30847))
* **identity:** integrate atomic admission publication ([777edea](https://github.com/mikeng-io/nora/commit/777edea238fe43b204f1310bf323f2744e470acd))
* **identity:** integrate default workspace admission guard ([7269e49](https://github.com/mikeng-io/nora/commit/7269e494088d746fe0d7577a430665d6844308dc))
* **identity:** integrate exact admission invocation and replay ([c57ca24](https://github.com/mikeng-io/nora/commit/c57ca24fb68a1c3374a90e8add4ab1560ba75109))
* **identity:** integrate private admission preflight and outcomes ([6606db0](https://github.com/mikeng-io/nora/commit/6606db019697f0b05a6196dc93d9cd344fddbe1f))
* **identity:** keep parsed room intents in their validated literal types ([c7a752c](https://github.com/mikeng-io/nora/commit/c7a752cecc41e873901add8a1b35fbc39712a8c8))
* **identity:** keep the integrated member catalogue within its token ceiling ([cf04a24](https://github.com/mikeng-io/nora/commit/cf04a24171496ccfe2e06a1c3bfd630ea7dc6269))
* **identity:** keep the managed directory fake callable ([8f0aac3](https://github.com/mikeng-io/nora/commit/8f0aac3f5f1b05d809216dba66bbbf593f200f5f))
* **identity:** leave unavailable durable admission pending ([7f08cd7](https://github.com/mikeng-io/nora/commit/7f08cd76bdf98653196ea694fcb893db30dbd6ff))
* **identity:** managed backend answers memory composition and source reads ([eed8e52](https://github.com/mikeng-io/nora/commit/eed8e52f91f9952383149002133334f569174ac7))
* **identity:** observe resolved bridge senders for group enrichment ([b04b03a](https://github.com/mikeng-io/nora/commit/b04b03a44f08fd16ee371ecccc2bc70874ed5338))
* **identity:** preserve captured effects and explicit replay receipts ([3b37f24](https://github.com/mikeng-io/nora/commit/3b37f244ad8b304470ef5107a0a38521dd228385))
* **identity:** preserve file-predicate authority equivalence in admission ([ba637c5](https://github.com/mikeng-io/nora/commit/ba637c5e619ccf046e54f6c3a8552cbd00e335fc))
* **identity:** preserve membership support per service collection ([6de1908](https://github.com/mikeng-io/nora/commit/6de190873c8f8fe8bb2fb2ff9f790d628630c6ce))
* **identity:** preserve other membership support on direct withdrawal ([14b1e9c](https://github.com/mikeng-io/nora/commit/14b1e9ced07c672704b716019b9c08caf06f1c29))
* **identity:** preserve scoped names through transcript reads ([4e53c2a](https://github.com/mikeng-io/nora/commit/4e53c2abd184fc085741fb23e4929dc1e7c7861d))
* **identity:** preserve scoped profile partial outcomes ([3fae478](https://github.com/mikeng-io/nora/commit/3fae478d9b8c2536d96554d319ea058173ad08cb))
* **identity:** preserve truthful recovery across integrated callers ([13fbf52](https://github.com/mikeng-io/nora/commit/13fbf5292a0140aa727d80cc98d5d700b2894665))
* **identity:** project managed portal backend and issuer credentials ([8323d26](https://github.com/mikeng-io/nora/commit/8323d2658bb637baa6591ae22b7c49c015ed3c59))
* **identity:** prove admission Kratos ownership across restarts ([563bb3e](https://github.com/mikeng-io/nora/commit/563bb3e92339933be1c994834d9baeb16afaa8a2))
* **identity:** qualify room registration keys by platform ([0872aa1](https://github.com/mikeng-io/nora/commit/0872aa115c88b768971189a98427e24fd7020a79))
* **identity:** read current managed lineage and location audiences ([3c0aebf](https://github.com/mikeng-io/nora/commit/3c0aebf0d127d9572634d2c390210e07a59b6d67))
* **identity:** read managed social preferences from Kratos traits ([125e16f](https://github.com/mikeng-io/nora/commit/125e16f8827cdb2d7d7a5ba04b0270a70958cd3f))
* **identity:** recheck backend standing before displaying consent outcomes ([4571b1b](https://github.com/mikeng-io/nora/commit/4571b1bb3da1c7e407bf823b9b04a5d180666b53))
* **identity:** recheck roster freshness during recovery ([9b9bc5e](https://github.com/mikeng-io/nora/commit/9b9bc5e96e51e668aa881baad9323ccd1a80f3bb))
* **identity:** reconcile selected backend composition types ([da3413b](https://github.com/mikeng-io/nora/commit/da3413b9bb5fd07b21676caa3efdfc22ef31990b))
* **identity:** recover interrupted link preparation without orphaning publication holds ([e0002b9](https://github.com/mikeng-io/nora/commit/e0002b98ef4cdf785b809f08fbc416abb2da1f3a))
* **identity:** recover the exact room registration on an authenticated retry ([03e6805](https://github.com/mikeng-io/nora/commit/03e6805590097d3ca18f9677ee76e411ba72a848))
* **identity:** refuse ambiguous OAuth consent state ([117d842](https://github.com/mikeng-io/nora/commit/117d84216fff4d14be0c0e1f8fb16afc74166f17))
* **identity:** refuse lossy wildcard admission ([caeb16b](https://github.com/mikeng-io/nora/commit/caeb16b64a7f9c17ad9e0336e8683ab5b7f9c2b4))
* **identity:** refuse revoked bindings when resuming registration ([5a15ab3](https://github.com/mikeng-io/nora/commit/5a15ab36931a4083c84764ddb261368cee259dfa))
* **identity:** refuse roster departures without a fresh producer-stamped observation ([5a36642](https://github.com/mikeng-io/nora/commit/5a36642179a14e3e194d6b6bc393f8f1e59d209f))
* **identity:** register observed accounts without nature classification ([283038f](https://github.com/mikeng-io/nora/commit/283038f60216541bf39db136488c982f5573d508))
* **identity:** render scoped names through room contexts and egress ([6ee6dfa](https://github.com/mikeng-io/nora/commit/6ee6dfa8397541ba1e819339bcceedef6adb20c9))
* **identity:** repair durable slot ownership, pre-read authentication, and partial-write honesty ([90d033f](https://github.com/mikeng-io/nora/commit/90d033f3f76c119de6b370609f7f3c3199b5f483))
* **identity:** repair integrated Python lint failures ([1b05d10](https://github.com/mikeng-io/nora/commit/1b05d10eac002957ef5fe3b7354303bb08ad7985))
* **identity:** report committed profile effects honestly ([a298ab7](https://github.com/mikeng-io/nora/commit/a298ab71d7c6a15617bc492f285decda723164e7))
* **identity:** report uncertain room mutations without promising recovery ([66d956c](https://github.com/mikeng-io/nora/commit/66d956cb0ff0e705989a5f38b1b598645362a8b9))
* **identity:** reprotect resumed admission and prove atomic visibility ([15b6f5b](https://github.com/mikeng-io/nora/commit/15b6f5b5b6832b1bf955294e36559d49a83272b9))
* **identity:** require confirmed unlink session revocation ([f7debb3](https://github.com/mikeng-io/nora/commit/f7debb3bb66d5ef995921f0e7f6d7e040444b88f))
* **identity:** resolve background room names through selected access ([078e24a](https://github.com/mikeng-io/nora/commit/078e24af5300ad70377d25df93ad1cbc75ba8669))
* **identity:** resolve managed presence from current account ownership ([ad26c74](https://github.com/mikeng-io/nora/commit/ad26c745fef86dbcb6b09de22b396d22fa95c3f0))
* **identity:** resolve saved route names through current managed circles ([3d05aa2](https://github.com/mikeng-io/nora/commit/3d05aa2bcf85897f60abd94847382c79ac41a861))
* **identity:** resume managed journals in the running process ([8fcc8f6](https://github.com/mikeng-io/nora/commit/8fcc8f6d36b5a7509eb146f33520a119b7025e3d))
* **identity:** retain canonical background history after restart ([e107a90](https://github.com/mikeng-io/nora/commit/e107a9032d463163b6043b2cf780467c545f73b2))
* **identity:** retain canonical supplied speaker labels for egress ([2f78c20](https://github.com/mikeng-io/nora/commit/2f78c205abc430bde4004496ec8733a60f943236))
* **identity:** retain failed session revocation readbacks at the registry ([27b0c09](https://github.com/mikeng-io/nora/commit/27b0c09bdd3e33bc64c3e2a69275b72f6e46dd78))
* **identity:** retain file graph preferences without an access facade ([f623152](https://github.com/mikeng-io/nora/commit/f62315213866cc2ce5137b6b49c9bed558e05f8f))
* **identity:** retain managed state in system-time history ([b4fc29a](https://github.com/mikeng-io/nora/commit/b4fc29ab51f599e1113f2165b784353c1928a648))
* **identity:** retain room-view preconditions after extraction ([00f50ce](https://github.com/mikeng-io/nora/commit/00f50ceb62be2462429246ceee1f403e318f7445))
* **identity:** retain the exact admitted source snapshot ([9e02751](https://github.com/mikeng-io/nora/commit/9e027513c50daa3e483641362e899ad4c043be25))
* **identity:** retain the required member catalogue trigger ([1f68b24](https://github.com/mikeng-io/nora/commit/1f68b249ec546eab4599984bbe7ddfde48df8e27))
* **identity:** revalidate profile holders at commitment and preserve retries ([ffdd192](https://github.com/mikeng-io/nora/commit/ffdd19227c01f6e53dddaec3b443d2c13f311363))
* **identity:** screen blank names, retired ids and mid-read source people ([24c0331](https://github.com/mikeng-io/nora/commit/24c033102de73c2eebe0ace6dc5b5f96800c39c5))
* **identity:** screen managed source names before external reads ([46310c5](https://github.com/mikeng-io/nora/commit/46310c5fa7f4028c93bd007ebb1ba04229966b42))
* **identity:** screen people introduced by later cognition reads ([9b7ccc0](https://github.com/mikeng-io/nora/commit/9b7ccc0bf5833cfb4701404e6f24f088183fd8bb))
* **identity:** use selected authority in standalone analytics ([5a2b921](https://github.com/mikeng-io/nora/commit/5a2b9215c96308730c21600021762ef75e72623b))
* **identity:** use selected collective members and social consent ([e3aa3b5](https://github.com/mikeng-io/nora/commit/e3aa3b5e980b59a9ef8e187d4fc85d1ff309969e))
* **identity:** validate fresh Ory services and empty-session revocation ([705ced1](https://github.com/mikeng-io/nora/commit/705ced1c024ecd3fcc32b1ae678ef43c41b9a75d))
* **identity:** validate resumed ownership even before its checkpoint ([90d18d2](https://github.com/mikeng-io/nora/commit/90d18d212e78d22e6aab63f1280f76b60f05836d))
* **identity:** verify admission authority contracts and negative access ([9562f43](https://github.com/mikeng-io/nora/commit/9562f4356285579889bb95cbc086b0fcb485ee26))
* **identity:** wire selected access into background and offline consumers ([f91dd3f](https://github.com/mikeng-io/nora/commit/f91dd3fbd5b4b38649b922d317f521bda3d2b1eb))
* **managed:** bind admission invocations to one captured effect ([bc0a3a6](https://github.com/mikeng-io/nora/commit/bc0a3a69ec1ad226eab7ec3fee4a154ea47f918b))
* **people:** conform member tool description to policy ([4e941f2](https://github.com/mikeng-io/nora/commit/4e941f2da00324a9df7b68424d5e3ad1819ea5e3))
* **people:** guard room target resolution before reads and at commitment ([d452006](https://github.com/mikeng-io/nora/commit/d452006f868b951c68ee929d3b7c45bf42d687fd))


### Changes

* **identity:** run the managed Ory gate on every pull request head ([521de7e](https://github.com/mikeng-io/nora/commit/521de7ee70a9e47ba583ee82ebefca70dd5bd343))

## [7.19.9](https://github.com/mikeng-io/nora/compare/v7.19.8...v7.19.9) (2026-11-18)


### Features

* **eval:** measure production journeys with canonical evidence ([d343361](https://github.com/mikeng-io/nora/commit/d3433614e1b7c2329542694a165e68aba3220d3a))


### Bug Fixes

* **eval:** bind computer Redis to the isolated journey service ([eca8796](https://github.com/mikeng-io/nora/commit/eca879655d294751739773a01e8bad32c935a142))
* **eval:** close blob custody during composition teardown ([8aaf61a](https://github.com/mikeng-io/nora/commit/8aaf61a9772f6fbcb03e2b1b3ad2f22c9d7cae8f))
* **eval:** cover declared subject occasions and repeatable reads ([3e0f3d7](https://github.com/mikeng-io/nora/commit/3e0f3d7558c96c0949243f831ea8db3d71ff56e4))
* **evals:** bind discovered OAuth token endpoints to playback ([249f492](https://github.com/mikeng-io/nora/commit/249f492495c1fa1bb66f48ebd803b77153a20c0e))
* **evals:** bind generated adaptor answers at the subject boundary ([16fff07](https://github.com/mikeng-io/nora/commit/16fff070e80c531e3daa0d3b9cfb33b5110ecfa9))
* **evals:** defer OTLP export until isolation closes ([a3337d4](https://github.com/mikeng-io/nora/commit/a3337d4deb529b0e4850058606a640c946bbd89d))
* **evals:** print scoped journey accounting and satisfy size gates ([e50f252](https://github.com/mikeng-io/nora/commit/e50f2527f3dd5a20d5bb5d88d280547ee8afb4c7))
* **evals:** retain explicitly declared generated services beside recordings ([9459b71](https://github.com/mikeng-io/nora/commit/9459b71456eb3b118c606f1e7c36d6bc5dcad6f9))
* **evals:** type the finite protocol request census ([106ee1c](https://github.com/mikeng-io/nora/commit/106ee1cc1ef3402d7df0466e5d43773ee8043284))
* **image-gen:** isolate OAuth issuers and rotating state ([acb8aa3](https://github.com/mikeng-io/nora/commit/acb8aa378a6a1664a95b40d2a043fc1176e2c72f))

## [7.19.8](https://github.com/mikeng-io/nora/compare/v7.19.7...v7.19.8) (2026-11-18)


### Bug Fixes

* **gc:** keep a branch that is the base of an open PR ([6d6e6f0](https://github.com/mikeng-io/nora/commit/6d6e6f0003217c5617db956098ab7ed5f627ae64))
* **gc:** remove nothing, worktrees included, when open PRs cannot be fully read ([1ba40db](https://github.com/mikeng-io/nora/commit/1ba40db4600868cd3530ce80147fd0e701a0f241))

## [7.19.7](https://github.com/mikeng-io/nora/compare/v7.19.6...v7.19.7) (2026-11-17)


### Features

* **scripts:** record each finished artifact's outcome with a settle step ([e1cb686](https://github.com/mikeng-io/nora/commit/e1cb6866bcdb273f2d25a0c09f6096ef5f1ab263))


### Bug Fixes

* **scripts:** derive the archived worktree from the branch, never from the caller ([1ff14ec](https://github.com/mikeng-io/nora/commit/1ff14ecd58367a90f8c329628d5c8aa49154f357))
* **scripts:** make archive a plain annotated tag; refuse dirty worktrees ([17b66d2](https://github.com/mikeng-io/nora/commit/17b66d2298ee172fcc61644b33240134c4f0ced8))
* **scripts:** make the archive tag the settlement record ([38b9f52](https://github.com/mikeng-io/nora/commit/38b9f52966842e4c6855a9c1c61f6ba9bd5c1195))

## [7.19.6](https://github.com/mikeng-io/nora/compare/v7.19.5...v7.19.6) (2026-11-17)


### Features

* **scripts:** retire merged branches and stale worktrees by rule ([b07b55d](https://github.com/mikeng-io/nora/commit/b07b55d9b804a2877ee6b8a7102521382f51a1a4))


### Bug Fixes

* **scripts:** accept no merge proof after a failed refresh ([44c03e4](https://github.com/mikeng-io/nora/commit/44c03e415edd6b9416de303095ed0f67d7aa2ec1))
* **scripts:** ignore configured fetch mappings when refreshing before classification ([80b7381](https://github.com/mikeng-io/nora/commit/80b7381f354e4c671e83f1e8bae632d106c5422c))
* **scripts:** keep a failed remote delete a failure and recheck stale registrations ([e9a8765](https://github.com/mikeng-io/nora/commit/e9a876529fd48623b0ac3e1250facf362705b262))
* **scripts:** make gc fresh, leased and scoped to classified removals ([3dbe6ab](https://github.com/mikeng-io/nora/commit/3dbe6ab22f0f0d0d4c855fedd21a3e61e775df70))
* **scripts:** prune only remote-tracking refs before classifying ([f38ec85](https://github.com/mikeng-io/nora/commit/f38ec8540c8028bf6cf572c2306566eecdd53fe4))

## [7.19.5](https://github.com/mikeng-io/nora/compare/v7.19.4...v7.19.5) (2026-11-15)


### Features

* **identity:** pin the managed-mode operation contract and platform account proofs ([563d578](https://github.com/mikeng-io/nora/commit/563d57864be013dad4d713fe313a70286972c457))


### Bug Fixes

* **identity:** enforce revision and permission contract boundaries ([e46cf90](https://github.com/mikeng-io/nora/commit/e46cf9081a680f38129e7ae63a8bed444980cec0))
* **identity:** repair the managed contract's invariants and consent semantics ([e80a23e](https://github.com/mikeng-io/nora/commit/e80a23e034175e4503a044daf69fff1eedc104ac))

## [7.19.4](https://github.com/mikeng-io/nora/compare/v7.19.3...v7.19.4) (2026-11-15)


### Features

* **identity:** expose the exact platform account a presented id binds ([7dc1cfa](https://github.com/mikeng-io/nora/commit/7dc1cfa775a6cd1ac41c19a23f26b6953fdd9c4f))

## [7.19.3](https://github.com/mikeng-io/nora/compare/v7.19.2...v7.19.3) (2026-11-15)


### Maintenance

* origin/master into managed identity design, retain media recovery and release metadata ([65fbdda](https://github.com/mikeng-io/nora/commit/65fbddad08966df2189ff5092251700b9dcfec93))

## [7.19.2](https://github.com/mikeng-io/nora/compare/v7.19.1...v7.19.2) (2026-11-15)


### Bug Fixes

* **media:** bound a chunked video read and recover its timed-out windows ([9cf9f49](https://github.com/mikeng-io/nora/commit/9cf9f49be2119b5d7af0d131f0c192ee3c40a956))
* **media:** hand the item look's deadline to a video read's recovery ([fe8d3cf](https://github.com/mikeng-io/nora/commit/fe8d3cf75ecaedd401eebe6f29652c4975152c4e))
* **media:** preserve partial results when recovery exhausts its allowance ([bf030bc](https://github.com/mikeng-io/nora/commit/bf030bc5dcbea3a584993bfd4157fd1ff7280f06))

## [7.19.1](https://github.com/mikeng-io/nora/compare/v7.19.0...v7.19.1) (2026-11-14)


### Maintenance

* **eval:** align section citations with the consolidated subject contract ([521a31e](https://github.com/mikeng-io/nora/commit/521a31e238a6c50ce6f28d1a190331130a795e8d))

## [7.19.0](https://github.com/mikeng-io/nora/compare/v7.18.12...v7.19.0) (2026-11-14)


### Features

* **speech:** add configurable local Qwen HK transcription ([4e5a8fb](https://github.com/mikeng-io/nora/commit/4e5a8fbf9cb9a22fd70f1b04f1366ddee738e128))


### Bug Fixes

* **cognition:** validate replay reads and explain lesson evidence refusals ([118aeab](https://github.com/mikeng-io/nora/commit/118aeab7868ef9759b4268983db55fb3f72aad44))
* **memory:** keep graph walks within their budget without JIT compilation ([a7370fa](https://github.com/mikeng-io/nora/commit/a7370fa8a4bf2f21c1b8f1ded78aadd4eab48c3d))
* **speech:** preserve readout context at long audio partitions ([d08be14](https://github.com/mikeng-io/nora/commit/d08be140fb2a7657cec8ddde0fe722032ee3f0e3))

## [7.18.12](https://github.com/mikeng-io/nora/compare/v7.18.11...v7.18.12) (2026-11-13)


### Bug Fixes

* **eval:** a replay sandbox carries the code-owned graph relations ([0730edc](https://github.com/mikeng-io/nora/commit/0730edc3e53362d5f54a8ae8ac59aa87c0940c56))

## [7.18.11](https://github.com/mikeng-io/nora/compare/v7.18.10...v7.18.11) (2026-11-13)


### Features

* **memory:** entries are reachable from their subjects and the Cognition loop sees what it already read ([c43f8dc](https://github.com/mikeng-io/nora/commit/c43f8dc3e5a59b37a45396f3709b23fb8f7563f9))


### Bug Fixes

* **memory:** an about relation needs every citation eligible in its unit ([a4a8548](https://github.com/mikeng-io/nora/commit/a4a85481f049b81a4a2b48afb19e819eba5ed937))
* **memory:** one projection path owns about relations, evidence scope and event cites custody ([024e8b7](https://github.com/mikeng-io/nora/commit/024e8b779e33b41902d43036506203b8b6a68152))
* **memory:** the build's checks follow its moved lines and new column ([7d7fc98](https://github.com/mikeng-io/nora/commit/7d7fc98c709d5cc3a04120eabb8a77c461df361b))


### Changes

* **integrations:** remove Pulse from Nora ([ea5352d](https://github.com/mikeng-io/nora/commit/ea5352d60d0cbf815879d60282153331fd8fdec8))

## [7.18.10](https://github.com/mikeng-io/nora/compare/v7.18.9...v7.18.10) (2026-11-13)


### Bug Fixes

* **mini-nora:** finish idle controls and isolate lower-face expressions ([dd2f794](https://github.com/mikeng-io/nora/commit/dd2f794ebdf1033e14283598eb07944d5286bf59))
* **mini-nora:** preserve texture gutters and restore complete standing poses ([5fc5d38](https://github.com/mikeng-io/nora/commit/5fc5d38ccd91a5db6c6c90f104a4dfb08bcbd444))


### Changes

* **mini-nora:** retain the accepted full-resolution texture master ([195e763](https://github.com/mikeng-io/nora/commit/195e763fbffd50e8a5abe8ae0631193cac3c520b))

## [7.18.9](https://github.com/mikeng-io/nora/compare/v7.18.8...v7.18.9) (2026-11-13)


### Bug Fixes

* **eval:** a citation by its entry's uuid is grounded ([e8d46d4](https://github.com/mikeng-io/nora/commit/e8d46d40d20cf1133a070f37f0b1e88772b47583))
* **eval:** a judge error no longer stops the later wakes ([2e73415](https://github.com/mikeng-io/nora/commit/2e73415b49b10f3092e6aa15181a8682c7043405))
* **eval:** a report failure never rejudges or exits as PASS ([462a5a4](https://github.com/mikeng-io/nora/commit/462a5a44fd7489ace603b89c8cb871079d11532c))
* **eval:** a report-side failure keeps the wake and the chain ([7f830df](https://github.com/mikeng-io/nora/commit/7f830df5ff3d77d823ded0e89b95b8904e7dcc46))
* **eval:** advance a row edited twice between two wakes ([4bcf73d](https://github.com/mikeng-io/nora/commit/4bcf73d9938df85ffc0f8c42383cd14f75f91505))
* **eval:** the judge digest sends each lineage once ([e07f1cc](https://github.com/mikeng-io/nora/commit/e07f1ccec6aefb1e41e9a85f65eba9fde3f8c1a0))

## [7.18.8](https://github.com/mikeng-io/nora/compare/v7.18.7...v7.18.8) (2026-11-13)


### Bug Fixes

* **evals:** grade a call recorded with empty arguments ([fb24f80](https://github.com/mikeng-io/nora/commit/fb24f80d6c20f3b153711889af881c5192a7f847))
* **memory:** give the standalone-node maps their own names ([0102125](https://github.com/mikeng-io/nora/commit/0102125e461539836afef26c300224128052ca63))
* **memory:** keep partial when the index is still catching up ([409faa4](https://github.com/mikeng-io/nora/commit/409faa4d9db2a8f4876685b00e339585855f679f))
* **memory:** keep the partial status literal the vocabulary scan reads ([3a8c181](https://github.com/mikeng-io/nora/commit/3a8c181a01a68132789bda7ddc7780590071d407))
* **memory:** return scoped index matches without graph relations ([652e295](https://github.com/mikeng-io/nora/commit/652e2957c2759a3a49b494b16a06bfa72a371a35))

## [7.18.7](https://github.com/mikeng-io/nora/compare/v7.18.6...v7.18.7) (2026-11-12)


### Bug Fixes

* **agent:** keep authored prose when the send_reply repair cannot run ([4ecc24c](https://github.com/mikeng-io/nora/commit/4ecc24c05ed95f87d3d72d5f803a236816aed174))
* **agent:** keep the send_reply repair inside the declared runner ([6053ad1](https://github.com/mikeng-io/nora/commit/6053ad1853cd82dd8989be387523390b7f860319))
* **agent:** repair unsent replies with forced tool choice ([2802c2f](https://github.com/mikeng-io/nora/commit/2802c2fabe0ff05633f15e1ab5fb46cf94a49266))
* **agent:** repair unsent tag replies with a bounded named send_reply force (#710) ([d03368d](https://github.com/mikeng-io/nora/commit/d03368d506decde5be699b3f1be43650d7578845))
* **agent:** suppress prose recovery under an unresolved wire send ([a25fa57](https://github.com/mikeng-io/nora/commit/a25fa57cbe9e7bc372f728e970865df8db4bed11))
* **agent:** type the repair limits dicts for the app-layer mypy pass ([78fc12c](https://github.com/mikeng-io/nora/commit/78fc12ca07752aec828794e0e06b02fb6c5d653e))

## [7.18.6](https://github.com/mikeng-io/nora/compare/v7.18.5...v7.18.6) (2026-11-12)


### Features

* **eval:** the Cognition loop runs with every read open and reports availability first ([fe06ecf](https://github.com/mikeng-io/nora/commit/fe06ecf90a727c01ae3e4d3002294f659c1a15f3))
* **eval:** the production model drafts a case's positive checks on the host ([3a1658a](https://github.com/mikeng-io/nora/commit/3a1658ac8a6e0142844e92afc8b41a6458568d4a))


### Bug Fixes

* **eval:** a judge cites the entries it checked whenever the kind holds any ([49d4f94](https://github.com/mikeng-io/nora/commit/49d4f944075b7d459504de35cfad0675f28228c2))
* **eval:** a judge is checked for a served model and independence, not alias equality ([0c75164](https://github.com/mikeng-io/nora/commit/0c75164076e832a6d79ce293fdb62e1d82d5bdb4))
* **eval:** a judge's JSON object is read out of a fence or sentence, fields still checked ([744f0f0](https://github.com/mikeng-io/nora/commit/744f0f05d463096d29c1a28fca55d1d779144561))
* **eval:** availability reads a subject without a config as not set ([bd4fc7e](https://github.com/mikeng-io/nora/commit/bd4fc7e4492da797986b9586c0f518b2eb90734f))
* **eval:** judges may cite without a kind prefix, absence needs no citation, and a run can be re-judged ([3e7bf76](https://github.com/mikeng-io/nora/commit/3e7bf76a21ba189e96d7b032c25e85eecf07f85f))
* **eval:** name the tool outcome without a decision number in a docstring ([292a79e](https://github.com/mikeng-io/nora/commit/292a79e7c725614ea6e650505ef380e27e4020e4))
* **eval:** rejudge keeps run errors, listed Discord rooms get rosters, availability spans every wake ([aab8f79](https://github.com/mikeng-io/nora/commit/aab8f79079a040f42e1fcbdc0a648517390bda68))
* **eval:** the Cognition loop judges a bounded digest and reads real tool outcomes ([11b89ad](https://github.com/mikeng-io/nora/commit/11b89ade453569b2d25bfe3c29aa8a46c75ade14))
* **eval:** the frozen Discord roster reaches the session with Discord composed off ([48c1633](https://github.com/mikeng-io/nora/commit/48c1633cfc61d271ff82f93c0bbdd5f1a631189f))

## [7.18.5](https://github.com/mikeng-io/nora/compare/v7.18.4...v7.18.5) (2026-11-12)


### Features

* **eval:** report.html renders the whole run from the frozen output ([68ed6ae](https://github.com/mikeng-io/nora/commit/68ed6ae004d464adf3ef5eaf9d3f3ab29448b602))


### Bug Fixes

* **cognition:** the inspection takes the doctrine digest as optional ([ea45124](https://github.com/mikeng-io/nora/commit/ea451246e03971186efac204466d485a1406de5e))
* **eval:** advancing the Record supersedes open sandbox versions ([6950405](https://github.com/mikeng-io/nora/commit/6950405efdec3fb8acb0c95ac43fc679f8f821e4))
* **eval:** derive wake status, count copies exactly, own the report's light scheme ([31e03e3](https://github.com/mikeng-io/nora/commit/31e03e3ac2f6018f4d32915b9068ebc84906d50d))
* **eval:** each sandbox wake is offered its recorded batch, not all pending ([d3dd687](https://github.com/mikeng-io/nora/commit/d3dd6878a9a64a6c86a0127f4e7d44e6ae8c6084))
* **eval:** steps name themselves, rooms freeze, inspect captures context ([1b2c61f](https://github.com/mikeng-io/nora/commit/1b2c61fe973c06542a90687f2f677735c5bf8382))
* **eval:** the Cognition loop skips Record tables with no id sequence ([ce74c0d](https://github.com/mikeng-io/nora/commit/ce74c0d7af1087b9c37b886600132e11a967a0f9))

## [7.18.4](https://github.com/mikeng-io/nora/compare/v7.18.3...v7.18.4) (2026-11-12)


### Features

* **cognition:** the session writes the unit's topic accounts live ([a8de03c](https://github.com/mikeng-io/nora/commit/a8de03c6a9aee3d3be0a1b7ef96de8cb93580677))


### Bug Fixes

* **cognition:** entries cite real lineage and restore at a point in time ([1dee792](https://github.com/mikeng-io/nora/commit/1dee79279f8431a771c9e87a52958fa32c37fdf9))
* **cognition:** restore field order and cover entry lineage in snapshot gates ([2dd2011](https://github.com/mikeng-io/nora/commit/2dd2011d88dd3173c41372881251d5482263c380))
* **cognition:** topic accounts gate on lineage and retire with the store ([20d097f](https://github.com/mikeng-io/nora/commit/20d097ff9a328895a269cdf5387d6ea07ecc6e71))
* **eval:** the Cognition loop state diff reads Nora's topic entries ([94b57f3](https://github.com/mikeng-io/nora/commit/94b57f392948b0b0fec227c4205f6b3a9b828741))

## [7.18.3](https://github.com/mikeng-io/nora/compare/v7.18.2...v7.18.3) (2026-11-12)


### Features

* **evaluation:** the Cognition loop eval ([2373335](https://github.com/mikeng-io/nora/commit/2373335da7d0d41d7b15995cb6ac1770b8b29a68))


### Bug Fixes

* **evaluation:** bind the config under test and ground the verdicts ([409f1d6](https://github.com/mikeng-io/nora/commit/409f1d6285bccdc193d94b5556cfedbf6635db67))
* **evaluation:** close the delivery surface around the sandbox ([6d0dd30](https://github.com/mikeng-io/nora/commit/6d0dd30a739e21a3e3e3f86b55ab7b123c35af90))
* **evaluation:** compose a subject that cannot deliver ([3c67efa](https://github.com/mikeng-io/nora/commit/3c67efa91d2a54b18dc981c50de536b4ccfecc1f))
* **evaluation:** copy only the Record's history and bind trajectories to their wake ([d608c37](https://github.com/mikeng-io/nora/commit/d608c370427625ca444c5518fe6fc9ecb5cb351d))
* **evaluation:** follow the wiring split and close the discovery gap ([ca75add](https://github.com/mikeng-io/nora/commit/ca75add83336dbc70ee72126cdc50909f828c56a))
* **evaluation:** repoint fact-support judges at their surviving module ([9e77e32](https://github.com/mikeng-io/nora/commit/9e77e326fabc2e08fdeb14da93575ce9c9dc159f))
* **evaluation:** restore spike.load for the surviving judge-controls entry ([a63d330](https://github.com/mikeng-io/nora/commit/a63d330a3837f76cb8e962f208a8daea2bad5a26))
* **signal:** strip line breaks from the reactor's logged ids ([17f4bf8](https://github.com/mikeng-io/nora/commit/17f4bf8aec4114e2d06ecbfcd245c8096b172e5d))


### Changes

* **evaluation:** retire the frozen-evidence scorer entries ([97cc9e4](https://github.com/mikeng-io/nora/commit/97cc9e4df86375a5f0bdb94afed732b17ef1a51d))
* **evaluation:** retire the graph-only replay scorer ([2b844ae](https://github.com/mikeng-io/nora/commit/2b844ae3dd8bbf65057c3b95a1744fd1e8e5e1c3))

## [7.18.2](https://github.com/mikeng-io/nora/compare/v7.18.1...v7.18.2) (2026-11-12)


### Bug Fixes

* **discord:** read the roster only for a snowflake guild id ([a3b5f61](https://github.com/mikeng-io/nora/commit/a3b5f61197e9893d1d0c436bf7bba40c27fa16d0))

## [7.18.1](https://github.com/mikeng-io/nora/compare/v7.18.0...v7.18.1) (2026-11-12)


### Bug Fixes

* **evals:** restore the red CI checks after the design restate ([4b98e07](https://github.com/mikeng-io/nora/commit/4b98e07a70cd94430258bcef72cb8597ec2334d4))

## [7.18.0](https://github.com/mikeng-io/nora/compare/v7.17.7...v7.18.0) (2026-11-12)


### Features

* **cognition:** assemble shared governed context across loops ([b76f587](https://github.com/mikeng-io/nora/commit/b76f587821a0fdbbb37b2181a675b3727ba26cbf))
* **cognition:** resident read surface and candidate-aware admission ([f20c6ff](https://github.com/mikeng-io/nora/commit/f20c6ffe56d33774513cb66d38f92453d7774c62))
* **evals:** bind judge-only calibration to frozen controls and budgets ([033009f](https://github.com/mikeng-io/nora/commit/033009ff3bbaa1af78da9b781b7b0336ca586faa))
* **replay:** extend the frozen smoke cohort to an exact session count ([054d784](https://github.com/mikeng-io/nora/commit/054d7840ad99623cb6e5bf00c9051dec09c5cc81))


### Bug Fixes

* **app:** declare lazily-bound wiring names so mypy resolves the thunks ([6e39edd](https://github.com/mikeng-io/nora/commit/6e39edd79974ed9b28478e0321dfdd6c3f9195b1))
* **app:** restore dropped dream adaptor and annotate extracted wiring ([a702b2b](https://github.com/mikeng-io/nora/commit/a702b2b4f071a3f4c3908db8a09107c402d6be6a))
* **app:** the Google warning names the missing variables again ([c7eb127](https://github.com/mikeng-io/nora/commit/c7eb1275fc91ead8fc3cf122e454cf6c2dd26fdd))
* **ci:** a line moved unchanged is not a new CodeQL finding ([0138d83](https://github.com/mikeng-io/nora/commit/0138d8390755611a41af0388db879abb4c230bd7))
* **ci:** gate every CodeQL finding on an added line again ([e8670ed](https://github.com/mikeng-io/nora/commit/e8670edde3884ebef95cb241115022144e02b440))
* **cognition:** align empty-item and absence guidance ([310f7cc](https://github.com/mikeng-io/nora/commit/310f7cc7d1a2f0bae875910e27cdd6731679a06f))
* **cognition:** apply shared-material scope before empty-content decisions ([9dfdba8](https://github.com/mikeng-io/nora/commit/9dfdba822cddf34b32300603b1b7ada31589e00a))
* **cognition:** bind distinct to returned refusals and custody to cards ([848b27d](https://github.com/mikeng-io/nora/commit/848b27d16786337b3a7149e8d063ca4410c88293))
* **cognition:** close the prompt's contradictions and give the replay its own lane ([4e99162](https://github.com/mikeng-io/nora/commit/4e99162ca54e32eb08dba707da6ffbdbbe2ca7a8))
* **cognition:** consume canonical mentions and source identifiers ([03b46ae](https://github.com/mikeng-io/nora/commit/03b46ae8063f567b263e7a8a7669149dc7f75a24))
* **cognition:** drop the tool catalogue block from the Cognition prompt ([81033c9](https://github.com/mikeng-io/nora/commit/81033c98d2efb23f84343163c18e6d2c5874af01))
* **cognition:** keep what a wake changed whether or not anything is done ([1638a72](https://github.com/mikeng-io/nora/commit/1638a72cfc3ab2aac1b4eb81e8e1743784b2e665))
* **cognition:** keep writer guidance on conveyed information consistent ([e3f6e08](https://github.com/mikeng-io/nora/commit/e3f6e08261cff8e70b7fda08305d2735b797c137))
* **cognition:** preserve legacy completion and append stage guidance ([2f6d1a8](https://github.com/mikeng-io/nora/commit/2f6d1a856ec74feb20f7c22a4dda7d245d43ab38))
* **cognition:** preserve message authors and explicit replay sources ([05d1512](https://github.com/mikeng-io/nora/commit/05d1512ef60dc1c6262916230c629b8a365b9a11))
* **cognition:** read lesson evidence before the session row is written ([6e4ece3](https://github.com/mikeng-io/nora/commit/6e4ece3820834730f08608cd0b519f45bab6a808))
* **cognition:** register candidate custody only after the propose call succeeds ([53c3a08](https://github.com/mikeng-io/nora/commit/53c3a081d48794ed9e77406514847c26a9b92dc0))
* **cognition:** register the grounded composer and drop raw sender ids from grounding ([90dc9c2](https://github.com/mikeng-io/nora/commit/90dc9c2244079b052cdacd84ab87b371bac412d6))
* **cognition:** separate reported information from notebook decisions ([be8eac3](https://github.com/mikeng-io/nora/commit/be8eac3b6b3617e0b58e5c43a7a75adc15ef123b))
* **cognition:** share writer criteria with fact judges ([48f3c55](https://github.com/mikeng-io/nora/commit/48f3c5566c785324c80352c07e47cd5e6bae0fbf))
* **context:** complete shared context callers and contract readers ([ab264fe](https://github.com/mikeng-io/nora/commit/ab264fe1b2e1e2c5f3ac0243497126780be13c6d))
* **context:** explain typed evidence sources in the agenda ([d5d1795](https://github.com/mikeng-io/nora/commit/d5d179590d50f4c7a6b5854560c7bd56c805dd5e))
* **context:** preserve room custody and complete document evidence ([1c5594a](https://github.com/mikeng-io/nora/commit/1c5594ad5a0eabdc7dce1a937b5a2121ee53016b))
* **context:** retain canonical profile subject ids across occasions ([06cbe79](https://github.com/mikeng-io/nora/commit/06cbe79f2c6f716f58212275b3a5a278d6882951))
* **evals:** accept only the renderer's reads bindings and project recorded rows by key and text ([dff3cf8](https://github.com/mikeng-io/nora/commit/dff3cf8b203ba6dcffaf6340e45f785452bc1165))
* **evals:** align optional output fields with scoring semantics ([b2e6532](https://github.com/mikeng-io/nora/commit/b2e6532731941458778d581155bbeabe148e076e))
* **evals:** bind capture code and require active acceptance judges ([0932768](https://github.com/mikeng-io/nora/commit/0932768fc126a7b499d10df50d28a1b161a74779))
* **evals:** bind judging policy independently of the candidate ([7b7312a](https://github.com/mikeng-io/nora/commit/7b7312a9f4a9fbc42e1df092840bdc33aabd9ec0))
* **evals:** bind media attribution ruling and exact proof shape ([80a44ca](https://github.com/mikeng-io/nora/commit/80a44caf466ecd6b05ef4752c448e85d5bae5a46))
* **evals:** capture direct reply judge requests and model spans ([bcc1a06](https://github.com/mikeng-io/nora/commit/bcc1a06105f29f48c592a8fbfded99649c01be86))
* **evals:** clarify capture provenance and configuration refusals ([c79f1e3](https://github.com/mikeng-io/nora/commit/c79f1e3b49aee510e57d75c80d6eb50b7454bedf))
* **evals:** declare fixed memory judge output formats ([838cfde](https://github.com/mikeng-io/nora/commit/838cfde5b6dfabfd99eed2122a337d189ee486e5))
* **evals:** export authorized evaluation content to owner SigNoz ([6f95958](https://github.com/mikeng-io/nora/commit/6f959583be3e8050e30849bcc0b280491a126298))
* **evals:** export memory graph entrypoints and group wake cases ([143a9d1](https://github.com/mikeng-io/nora/commit/143a9d1db682021f382d1baf631d729569a8f0a7))
* **evals:** honor the frozen per-call judge output allowance ([bff1f17](https://github.com/mikeng-io/nora/commit/bff1f177cb6ab4b7c94b62aac84c069339d56095))
* **evals:** label snapshot locator provenance precisely ([4dc7395](https://github.com/mikeng-io/nora/commit/4dc7395c3ad3270e94a8de65860fc4ff25d3f20b))
* **evals:** pass fixed contracts through operator entrypoints ([50f900f](https://github.com/mikeng-io/nora/commit/50f900fd9cea81713647a59e666c939adb813c01))
* **evals:** pin bounded SDK retries and clarify inspection limits ([a7f0d51](https://github.com/mikeng-io/nora/commit/a7f0d513d6812e4dfd16cf92c83482627c95b70e))
* **evals:** preserve compatible judge requests with local schema checks ([78e25e4](https://github.com/mikeng-io/nora/commit/78e25e4f7289e5f18b6a4e38f0d98c3e6ba3840a))
* **evals:** preserve complete capture and truthful terminal reports ([0bd7d49](https://github.com/mikeng-io/nora/commit/0bd7d49a83abbf41500d7e639159ea9583a1b01f))
* **evals:** preserve equivalent repeated JSON values without selecting conflicts ([1ffa0cf](https://github.com/mikeng-io/nora/commit/1ffa0cf5f7edca340e4e7965591289085616a17f))
* **evals:** preserve replay outcomes and terminal budget evidence ([0999a8f](https://github.com/mikeng-io/nora/commit/0999a8ff200f626e1a609a5d5e7b6246b38bd12c))
* **evals:** print the operator trace reference ([7f8841c](https://github.com/mikeng-io/nora/commit/7f8841cae86e732e4720ceda90cd1b1b7a5b5999))
* **evals:** project the shown carrier binding into judged source rows ([98e2fca](https://github.com/mikeng-io/nora/commit/98e2fca59be7ebae8b6d7bc25601c094032e99ca))
* **evals:** reject ambiguous judge output and request strict formats ([a66aa21](https://github.com/mikeng-io/nora/commit/a66aa2155e14922e0e93f06be64696cd6100e6d3))
* **evals:** reject silent SDK string truncation ([3cd98ec](https://github.com/mikeng-io/nora/commit/3cd98ec7ca2ed1baf80c929a71e3239e469e18ab))
* **evals:** resolve export through the subject boundary ([eba7908](https://github.com/mikeng-io/nora/commit/eba79080e8a3e3173ba1a4464fc3ebb1553e1728))
* **evals:** retain truncated judge evidence and pin capture sources ([3918ca5](https://github.com/mikeng-io/nora/commit/3918ca50a4303818db9a8317fe756c20169e2577))
* **evals:** reuse the existing calibration configuration loader ([c3fa20c](https://github.com/mikeng-io/nora/commit/c3fa20c342e7d6b9a0cd01861175afe575121495))
* **evals:** reuse the subject projection when binding replay evidence ([a7dc48c](https://github.com/mikeng-io/nora/commit/a7dc48c4156b1b363c5a4d6b5c26b96035c3e7c8))
* **evals:** share measured cutoff with judge-only scoring ([23c2c9e](https://github.com/mikeng-io/nora/commit/23c2c9e6b9defc9799f753b5eec621fd3e9e04dd))
* **evals:** share the suite lock and preserve truthful calibration outcomes ([e5a728a](https://github.com/mikeng-io/nora/commit/e5a728a907cdd54033d2e22c434d63cb56100da3))
* **evals:** validate the same fact document that scoring consumes ([772af05](https://github.com/mikeng-io/nora/commit/772af05af27accfb5f12ad178a4066067baf6db4))
* **memory:** align citation custody and replay recovery with model input ([5bc5a63](https://github.com/mikeng-io/nora/commit/5bc5a6359785c0071277269f82266d4a6412157e))
* **memory:** require recovered tool calls and align attribute citations ([9208cc0](https://github.com/mikeng-io/nora/commit/9208cc07d2df246fadd687e29feaf0384c9f69a2))
* **replay:** refuse inspection flags on paid scoring modes ([907ae6d](https://github.com/mikeng-io/nora/commit/907ae6d94d1bbc4996f79eff84c3bcffb0267d6b))
* **replay:** report memory quality separately from execution completion ([e9ac9e2](https://github.com/mikeng-io/nora/commit/e9ac9e28eb37ffbc4126fc54318b62b872464c7b))
* **replay:** resolve plural locators without counting context rows ([2482f28](https://github.com/mikeng-io/nora/commit/2482f288528495d2e0078866b52de67b3d04c24d))
* **replay:** retain input parity and offline failure provenance ([eb76e47](https://github.com/mikeng-io/nora/commit/eb76e474b95e7db83b8518d4973700b22c14572f))
* **replay:** stop subsequent calls at the measured token cutoff ([19f5185](https://github.com/mikeng-io/nora/commit/19f518569fc466cda16e1c2e597d856efc0c85c5))
* **scripts:** point stale references at the moved client and store ([b8426af](https://github.com/mikeng-io/nora/commit/b8426afdab30173fb930dda0241b56f4ac47836d))
* **stt:** load SenseVoice from the model cache, not the hub ([668cd8a](https://github.com/mikeng-io/nora/commit/668cd8ab6e160a6847007984fb0210f48436af63))
* **tests:** re-point moved-wiring seams after the area split ([c486090](https://github.com/mikeng-io/nora/commit/c4860901d976e5d7b99872b3d9212c187fc0dd5f))
* **tools:** name the shared transcript in reply schemas ([4d4baac](https://github.com/mikeng-io/nora/commit/4d4baac52e59f727d85a38df82d80e5a7dcef990))


### Changes

* **cognition:** carry the unfinished prompt revision 2 from the stopped Astra run ([8a35ad1](https://github.com/mikeng-io/nora/commit/8a35ad17e4e7e60f656cdc43d67284f94104eae9))
* **cognition:** complete the OODA prompt and session outcome refactor ([b121697](https://github.com/mikeng-io/nora/commit/b121697f6cc132958a636e2cce8bb58aeae28a15))
* **cognition:** shorten the proactive OODA prompt and gate tool guidance ([289fb61](https://github.com/mikeng-io/nora/commit/289fb61385099b1a3d8f62fd04cbdb0bfd75fa63))

## [7.17.7](https://github.com/mikeng-io/nora/compare/v7.17.6...v7.17.7) (2026-11-11)


### Maintenance

* **agent:** drop trailing blank lines in moved tool files ([ffd7e27](https://github.com/mikeng-io/nora/commit/ffd7e277271b78cfd65c411103691e7926a3949d))
* **agent:** name the split steps and keep the size floor ([1e722a8](https://github.com/mikeng-io/nora/commit/1e722a8e6963852185c869fd2892800b331c37b4))
* **agent:** split build_tool_specs into the area adapters ADR 0037 defines ([cad5d6d](https://github.com/mikeng-io/nora/commit/cad5d6dd011786376052560b6dedc27f4cc36851))

## [7.17.6](https://github.com/mikeng-io/nora/compare/v7.17.5...v7.17.6) (2026-11-11)


### Maintenance

* **architecture:** group code by area with inward-only layers ([fc6c9cb](https://github.com/mikeng-io/nora/commit/fc6c9cb985a78d0c222d3eb79165616fa18110e7))

## [7.17.5](https://github.com/mikeng-io/nora/compare/v7.17.4...v7.17.5) (2026-11-10)


### Maintenance

* **conventions:** apply review findings to the guidance rewrite ([fc827e6](https://github.com/mikeng-io/nora/commit/fc827e6fb1f644e07f4692b883788ea61bad1a69))
* **conventions:** make the design bundle the anchor and stop append-only guidance ([26cf07a](https://github.com/mikeng-io/nora/commit/26cf07aca2c3945e9ffb1b118a57ba858f2a0f4f))

## [7.17.4](https://github.com/mikeng-io/nora/compare/v7.17.3...v7.17.4) (2026-11-10)


### Maintenance

* **conventions:** make git the decision log and ratchet code size ([99d1f96](https://github.com/mikeng-io/nora/commit/99d1f966a8c53905159b98e5ac2c86671f9946de))

## [7.17.3](https://github.com/mikeng-io/nora/compare/v7.17.2...v7.17.3) (2026-11-10)


### Features

* materialize web_fetch pages into fetched_pages, serve offset/about ([852cc11](https://github.com/mikeng-io/nora/commit/852cc119ab5e08e07409f49c714d4ac46c6e65d2))


### Bug Fixes

* **web_fetch:** purge expired fetched pages and hedge an about miss ([92131c1](https://github.com/mikeng-io/nora/commit/92131c1d5187c016cd7fd00e255c2735c9d682cf))
* drop env-name interpolation CodeQL flags in fetch_provider warnings ([6535791](https://github.com/mikeng-io/nora/commit/65357917aa115c13dac10cdfb2b840476ab7ad38))

## [7.17.2](https://github.com/mikeng-io/nora/compare/v7.17.1...v7.17.2) (2026-11-10)


### Bug Fixes

* **cognition:** carry the deployed session timeout into the claim backfill ([bc83d10](https://github.com/mikeng-io/nora/commit/bc83d10397d9baf8adb6cc80ea5675464923fa39))

## [7.17.1](https://github.com/mikeng-io/nora/compare/v7.17.0...v7.17.1) (2026-11-10)


### Features

* **cognition:** execute subconscious sessions through DreamerRuntime under one due_tick authority ([34420c0](https://github.com/mikeng-io/nora/commit/34420c00fc8a0200c1d7df735dd0eb1c16de625b))


### Bug Fixes

* **cognition:** bound the pending read by a materialized set, not a scan ([9040393](https://github.com/mikeng-io/nora/commit/9040393d8d922b7a63d2cab4e5b069b2a7dc1110))
* **cognition:** consume stimuli by claim rows, not an enumerated watermark ([749ab17](https://github.com/mikeng-io/nora/commit/749ab172d57144e2ee6a7453fe88c776d9ebbd47))
* **cognition:** own session tasks on the Dreamer lane; exact arrivals; lossless bounds ([30ea66f](https://github.com/mikeng-io/nora/commit/30ea66fba9cd4aabae42e4a8a379bc01d880ad07))
* **cognition:** restore session spending, due_tick authority and bounded reads ([8ff8baa](https://github.com/mikeng-io/nora/commit/8ff8baa22803657ebf38ca674bde9f8b506513cb))
* **cognition:** serialize pending-set seeding with concurrent appends ([19be04b](https://github.com/mikeng-io/nora/commit/19be04ba274104c513a6e5296b4404d507c73cee))
* **cognition:** type the session dispatch and run_agent defaults; lint clean ([6e7a66e](https://github.com/mikeng-io/nora/commit/6e7a66edc4afec27293310d99dcddd643d59aeae))
* **evals:** make the run-budget guard and evidence joins hold on openai 3 and Strands 1.64 ([53c28a8](https://github.com/mikeng-io/nora/commit/53c28a82f03f1305c61213056a24a3684b3392b9))

## [7.17.0](https://github.com/mikeng-io/nora/compare/v7.16.7...v7.17.0) (2026-11-09)


### Features

* **computer:** acquire scoped VMs on demand and stop quiet owned disks ([e8b9c22](https://github.com/mikeng-io/nora/commit/e8b9c227cfcac1c78677b33736a02932afeb2244))


### Bug Fixes

* **computer:** reconcile real guest quiet state and owned VM recovery ([905e137](https://github.com/mikeng-io/nora/commit/905e13706a133bcb97984d6958d2f6dcb58c188c))

## [7.16.7](https://github.com/mikeng-io/nora/compare/v7.16.6...v7.16.7) (2026-11-09)


### Bug Fixes

* **doctrine:** allow chat metaphors within grounded self experience ([15b04d2](https://github.com/mikeng-io/nora/commit/15b04d2037d2ee1edbc3ba84cc4b0a89df0d37d5))
* **doctrine:** answer origin questions as public provenance ([17eb29c](https://github.com/mikeng-io/nora/commit/17eb29c56629f410040a9821a6b9acb5279e6726))
* **doctrine:** carry the public name into older observation targets ([ae9cf62](https://github.com/mikeng-io/nora/commit/ae9cf62809b164ec12ac5f568c01b717a67b3508))
* **doctrine:** establish the subject before choosing follow-up ([4d94d44](https://github.com/mikeng-io/nora/commit/4d94d44f676460620c51402ab7fb6be509d1bd1e))
* **doctrine:** give a complete source link without assigning access ([f0d7774](https://github.com/mikeng-io/nora/commit/f0d777482f862d09af79c156bbeb1f7029dc9a78))
* **doctrine:** ground self experience in received evidence ([369cf4f](https://github.com/mikeng-io/nora/commit/369cf4f70ff674da43c82077d0209aa24e208c70))
* **doctrine:** preserve speaker and modality when grounding a turn ([5d9ff01](https://github.com/mikeng-io/nora/commit/5d9ff01aa8666ecd587d6bd99a311a515979a486))
* **doctrine:** reconcile grounding classification and audit scope ([b1bde4e](https://github.com/mikeng-io/nora/commit/b1bde4e36f5f93cf123b6238b442754dd152d576))
* **doctrine:** restore source priority and bind case acceptance ([a8fb835](https://github.com/mikeng-io/nora/commit/a8fb8350c5cea0b90449c853d2ecb6a76fda3107))
* **evals:** align contextual grading and refuse incomplete evidence ([cca0f92](https://github.com/mikeng-io/nora/commit/cca0f92e718cfe1ca5c94d7bc14c844b1087c7f9))
* **evals:** bound judge draws and isolate index capability checks ([13b59e8](https://github.com/mikeng-io/nora/commit/13b59e807ac9844e8ad71e6c7e039f3c00f66b7d))
* **evals:** describe the rendered source window accurately ([0e3a545](https://github.com/mikeng-io/nora/commit/0e3a545eaf7a0b29c06ebc4fa217cdbca84a187c))
* **evals:** distinguish conditional examples from actual reports ([ac5923a](https://github.com/mikeng-io/nora/commit/ac5923a1217d28764e5e8b8d03d1fc9e0f27bb46))
* **evals:** give reply judges the captured clock ([bacc7f4](https://github.com/mikeng-io/nora/commit/bacc7f476c4ef99b7c79f9a8bfb15ac20518830f))
* **evals:** ground identity judgements in the rendered context ([4ae7680](https://github.com/mikeng-io/nora/commit/4ae7680732e0af3b3f7d08060ae22e646bc6848e))
* **identity:** carry Markdown names through every agent loop ([03aaaf4](https://github.com/mikeng-io/nora/commit/03aaaf4bcdf91d0c9f286ffb2a8738b90f8a426b))

## [7.16.6](https://github.com/mikeng-io/nora/compare/v7.16.5...v7.16.6) (2026-11-08)


### Maintenance

* **memory:** remove the retired per-message extraction worker ([107fa51](https://github.com/mikeng-io/nora/commit/107fa51c13640689284808d75cd31db674b29fa1))
* Merge branch 'master' into refactor/remove-extraction-worker ([d72dd1a](https://github.com/mikeng-io/nora/commit/d72dd1acd37adcb753c900c3ba979983effae06e))
* Merge branch 'master' into refactor/remove-extraction-worker ([36f5f3f](https://github.com/mikeng-io/nora/commit/36f5f3f6fcf9c1f80b4674df7f37ad3ab42fe33b))

## [7.16.5](https://github.com/mikeng-io/nora/compare/v7.16.4...v7.16.5) (2026-11-08)


### Bug Fixes

* **platform:** hold the bridge identity wait to its wall-time bound ([7ac1321](https://github.com/mikeng-io/nora/commit/7ac13218c70d3f3cf4cf3ca93e4e661440abe54a))
* **platform:** wait for a starting bridge's identity instead of exiting ([9ca28c2](https://github.com/mikeng-io/nora/commit/9ca28c200552132d8d545ba5507d5105be730650))

## [7.16.4](https://github.com/mikeng-io/nora/compare/v7.16.3...v7.16.4) (2026-11-07)


### Bug Fixes

* **ci:** close six selection and record-safety defects from review ([6adca1b](https://github.com/mikeng-io/nora/commit/6adca1b0448f66a13c9de9fcb2edfa82e40df2ef))
* **ci:** close two soundness defects in selection and release eligibility ([df774e8](https://github.com/mikeng-io/nora/commit/df774e8dc6e50370b7aff436a8d829451e380b9d))
* **ci:** completeness-check the import graph; require regular files in release diffs ([15f0022](https://github.com/mikeng-io/nora/commit/15f0022db88cc766b0222129da0180a2f91a7e41))
* **ci:** replace the hand-written import resolver with grimp; bound release eligibility to byte shape ([c2126af](https://github.com/mikeng-io/nora/commit/c2126af3bb4b1bcea4a003bfc1bf8b535a6162f6))
* **cognition:** drop the attribute-outcome claims, narrow the tag exemption ([8c7383f](https://github.com/mikeng-io/nora/commit/8c7383f1faec5e1479b3ff221d3d5c06de93ce2c))
* **cognition:** make attribute refusals honest about retry and own their cite ([e063553](https://github.com/mikeng-io/nora/commit/e063553257ba37ff8a30850c535a11b37e27ed90))
* **cognition:** make refusal feedback part-aware and crash-free ([f519327](https://github.com/mikeng-io/nora/commit/f5193270aefe752d0baf9a9082d31e1b89022d4f))
* **cognition:** report an attribute's real admission outcome, scope the tag exemption ([53afa0a](https://github.com/mikeng-io/nora/commit/53afa0a96a9f3a7b2b8a05028676d34feeb389e9))
* **cognition:** restore the reading time contract and make refusals repairable ([e9a5666](https://github.com/mikeng-io/nora/commit/e9a5666b2dd28fbcb30dfe02e32b39b9119bb4b6))
* **cognition:** steps 2 and 3 are the merged rewrite's own text ([200b9c8](https://github.com/mikeng-io/nora/commit/200b9c870e0a2926339fe04b27df9697db288843))
* **cognition:** write the session instruction's sections as headings ([5da94c3](https://github.com/mikeng-io/nora/commit/5da94c315e512b6d984d1e4b3d75be547ce501a8))
* **computer:** use native Chrome TLS and a fixed 1080p viewport ([70382e7](https://github.com/mikeng-io/nora/commit/70382e726258ea4c618ff838cb2e395941a3591e))


### Changes

* **cognition:** rewrite the session's memory instruction as the measured variant ([1d8b2dd](https://github.com/mikeng-io/nora/commit/1d8b2dd4e078095e58edb7e3c57081b7407fba50))

## [7.16.3](https://github.com/mikeng-io/nora/compare/v7.16.2...v7.16.3) (2026-11-07)


### Bug Fixes

* **eval:** share structural agenda parsing across replay consumers ([930426d](https://github.com/mikeng-io/nora/commit/930426dafd873bf854d59c5a6963baa10d110f8c))
* **eval:** validate diagnoses against all shown trajectory anchors ([442650c](https://github.com/mikeng-io/nora/commit/442650ca16feaa811c46d75f4e46e35c518708af))
* **replay:** bound statement trajectories and separate unavailable judges ([9204d8e](https://github.com/mikeng-io/nora/commit/9204d8e3440a4aba0fd7f73cb7c3421ec2371ebc))
* **replay:** derive fresh scope from expanded rendered source rows ([cd866c3](https://github.com/mikeng-io/nora/commit/cd866c3659a2ae8dce0365c6ef56eeb7d0c524b1))
* **replay:** keep support evidence to rendered rows and room attributes ([0c8860c](https://github.com/mikeng-io/nora/commit/0c8860cf45a6820a9cc2fe69fcb052f647ededdf))
* **replay:** preserve negative social source numbers when scoring ([2b38363](https://github.com/mikeng-io/nora/commit/2b38363560bff74038c742b0d17bcb6cb4ef6ecf))
* **replay:** reconstruct scoring from authoritative writer events ([59ab567](https://github.com/mikeng-io/nora/commit/59ab56790d9498941b9c81180cf493e83cd80d9e))
* **replay:** reject frozen trajectories that disagree with writer events ([29bd6a0](https://github.com/mikeng-io/nora/commit/29bd6a00415e7223fd61a4e1b67cec16a1182967))
* **replay:** require every recorded session in a rescore ([bd7cb40](https://github.com/mikeng-io/nora/commit/bd7cb40cc9f0cf3bb5f5ae610722728dc4a0c336))
* **replay:** resolve diagnostic source records and request judge identity headers ([7285959](https://github.com/mikeng-io/nora/commit/72859596dea5c6790ca2225c17e75cd7c35e6232))
* **replay:** retain failed proposals without using them as save boundaries ([7a078a4](https://github.com/mikeng-io/nora/commit/7a078a47611b7031e78a982b7b2d97ee229198e2))
* **replay:** score recorded rows and rescore private runs without writers ([6a61524](https://github.com/mikeng-io/nora/commit/6a615244d40d04a4ef53708f7d54789b88c1383d))

## [7.16.2](https://github.com/mikeng-io/nora/compare/v7.16.1...v7.16.2) (2026-11-07)


### Bug Fixes

* **bridge:** honor attachment upload limits before reading request bodies ([6d33fde](https://github.com/mikeng-io/nora/commit/6d33fdeb719d8114d9c325e179e0cabf13d3bc36))
* **discord:** constrain custody paths to validated filenames ([01f9811](https://github.com/mikeng-io/nora/commit/01f981111934818f9a2256885235d5fd035e6e59))
* **discord:** contain attachment access within resolved custody root ([8617a97](https://github.com/mikeng-io/nora/commit/8617a97cceb8499e9e1587d23f4d9372c305d9fc))
* **discord:** refuse conflicting attachment retries ([b65b2ae](https://github.com/mikeng-io/nora/commit/b65b2aee1c384b46a4f411d2398c730fcea66cc4))
* **media:** connect every bridge inbox to its custody reader ([2507ee6](https://github.com/mikeng-io/nora/commit/2507ee69331ae13b0cda54be926cccc4a3e0e467))

## [7.16.1](https://github.com/mikeng-io/nora/compare/v7.16.0...v7.16.1) (2026-11-07)


### Features

* **evals:** record private replay trajectories and fact diagnostics ([72042ad](https://github.com/mikeng-io/nora/commit/72042ad6a31bf29ddd693c32fe54cafa573320e9))


### Bug Fixes

* **evals:** pair pre-dispatch model cancellation lifecycle events ([cd0b14c](https://github.com/mikeng-io/nora/commit/cd0b14cff5acd9ea2ee9701e4a396f4905ec9dfb))
* **evals:** preserve captured structured calls and complete review verdicts ([6357164](https://github.com/mikeng-io/nora/commit/6357164538565d8298b5d5532564a4d64a00ad51))

## [7.16.0](https://github.com/mikeng-io/nora/compare/v7.15.25...v7.16.0) (2026-11-07)


### Features

* **computer:** scoped per-scope microVM runtime, FIFO admission, task-owned tabs ([1e11ebe](https://github.com/mikeng-io/nora/commit/1e11ebe0737a2f69730470d5fbfd1f8bae0a0f8f))
* **evals:** --subject-overrides and a hard run budget on model dispatch ([17c6238](https://github.com/mikeng-io/nora/commit/17c6238aa0e607fa76a02f8c105ccbc698cd287e))


### Bug Fixes

* **browser:** register the browser task context composer ([e69f105](https://github.com/mikeng-io/nora/commit/e69f105e8986e69fed3b39ea474c088c377bab48))
* **ci:** join computer and profile migrations and handle exited proc reads ([9a23e22](https://github.com/mikeng-io/nora/commit/9a23e2213f129bd557bc84184dc8feeb539cd29d))
* **computer:** cleanup joins the elected owner, clientless popup supervision, fail-closed boot identity ([7f26aa4](https://github.com/mikeng-io/nora/commit/7f26aa40a8be7465f4c9dfa5790165c98280b39a))
* **computer:** close reviewed admission, lifecycle and artifact custody gaps ([9310de1](https://github.com/mikeng-io/nora/commit/9310de1011eee2bfc76d6c7bb7cfbb101d2e4fb0))
* **computer:** close scoped readiness gaps in authority, ownership, delivery, lifecycle, browser and eval ([4a7e412](https://github.com/mikeng-io/nora/commit/4a7e412d64cf4a39de4c23bec8811bf565fa9f3a))
* **computer:** close the remaining R2 B2 caller boundaries ([15b6da2](https://github.com/mikeng-io/nora/commit/15b6da2b726a9a6cb318c379f9ce3108fa1306e4))
* **computer:** contracts-CI — settle converges any pending on a terminal row ([8bc5c37](https://github.com/mikeng-io/nora/commit/8bc5c3759956fd5c73f4e106b8a1f3b9f87202c9))
* **computer:** delivery intent never enters the serialized pending map ([ed3b40e](https://github.com/mikeng-io/nora/commit/ed3b40e5da3d1de459189ea459c0139e2878fc0e))
* **computer:** disambiguate retained-result registry lookup ([e513826](https://github.com/mikeng-io/nora/commit/e513826de6646b9b0c24d3996098ae9d29e69cd4))
* **computer:** distinguish browser work from page text in the runtime skill ([e1ccf71](https://github.com/mikeng-io/nora/commit/e1ccf7136280e8c38c3d1c663f155d203857e7f7))
* **computer:** durable one-slot FIFO, exact bindings and fail-closed scopes ([fd812b7](https://github.com/mikeng-io/nora/commit/fd812b7405d86643df82e41ab939180a8785e8d4))
* **computer:** durable single-owner pending-result journal under /app/state ([51b70b5](https://github.com/mikeng-io/nora/commit/51b70b52f72cb44fa78a07b725414838f53f8482))
* **computer:** durable-handoff boundary and restart-refusing corruption ([f1c2132](https://github.com/mikeng-io/nora/commit/f1c213274ceb0f687357d99ae373e74204107779))
* **computer:** failed delivery checkpoints return task identity, not the result ([3d75000](https://github.com/mikeng-io/nora/commit/3d75000df6aa8980e337376f01a786520aa4f970))
* **computer:** hold uncertain exits until guest quiet, retain lost results, one scoped idle owner ([e00164c](https://github.com/mikeng-io/nora/commit/e00164c84d48525a701737c551a3f60ff4ed12af))
* **computer:** one authoritative durable disposition, not two ([3fbdc40](https://github.com/mikeng-io/nora/commit/3fbdc408905b57203bddff62598fea7be8c67e7f))
* **computer:** persist retained pending results across restart ([9e8087b](https://github.com/mikeng-io/nora/commit/9e8087b3a76c7be9755a32d67704e48e866950e1))
* **computer:** preserve browser recovery and result ownership ([fd655a7](https://github.com/mikeng-io/nora/commit/fd655a7b12686425523be66cb8a8482a9873de46))
* **computer:** preserve disabled scoped credential delivery behavior ([43d08c9](https://github.com/mikeng-io/nora/commit/43d08c904f14b92ef7d6f1202447eee1fae1ffbc))
* **computer:** reap detached browser helpers under their lifetime owner ([0a9486d](https://github.com/mikeng-io/nora/commit/0a9486dfc026d35eeaa55bcdff7048497534bec8))
* **computer:** reconcile scoped runtime with contract gates ([a7a4e1b](https://github.com/mikeng-io/nora/commit/a7a4e1b33591611d4564a73179379e000e292bae))
* **computer:** resolve scoped Redis credentials before delivery admission ([d6d572a](https://github.com/mikeng-io/nora/commit/d6d572a17e34b9f933b4f07150d98902c35185f4))
* **computer:** retain scope ownership across failed result retries ([9e35bb3](https://github.com/mikeng-io/nora/commit/9e35bb3946e25eab72f8b9520d658842b6c8cc76))
* **computer:** retire tab bindings after confirmed browser shutdown ([574843c](https://github.com/mikeng-io/nora/commit/574843c4edf8ac605cf639fbdcb2225f72489aa1))
* **computer:** round-2 scoped runtime repair — claim serialization, real cancel, owned targets, per-request instance ([9745d16](https://github.com/mikeng-io/nora/commit/9745d16a1d26e7fcb82c5a9aa77e4b165a096e21))
* **computer:** validate composed browser exposure and isolate eval journals ([4a31a4a](https://github.com/mikeng-io/nora/commit/4a31a4a9537c3d42ed33d3e2f11a9ff95f3b07cc))
* **computerd:** flood guard kills the browser through its owner on Linux ([7d40468](https://github.com/mikeng-io/nora/commit/7d40468fc0d27a2769abbd1895d38268ce19546b))
* **evals:** CI repairs — domain-stdlib budget split, FakeHoncho official entry, truth-bound wording ([c2cf3e9](https://github.com/mikeng-io/nora/commit/c2cf3e9cec2bf92cba17dd9915563aa21c9fd67c))
* **evals:** a strict input-token bound is unsupported — refuse, don't approximate ([a9b404c](https://github.com/mikeng-io/nora/commit/a9b404c3e174e36d67fc28567152fe19f42c4e19))
* **evals:** bind browser journey receipts to successful call order ([7ac774e](https://github.com/mikeng-io/nora/commit/7ac774ec5243beb7dabede58d46518a4929d7cbd))
* **evals:** bounded transport — refuse no-ceiling requests, min-of-both ceiling, framed SSE, deadline-bound aread ([d96cc31](https://github.com/mikeng-io/nora/commit/d96cc3195358596736a7772b082b497154c198d7))
* **evals:** mechanical cleanups — dedup imports, mypy guards, single section-validate ([c734a63](https://github.com/mikeng-io/nora/commit/c734a63369f9f96c07a623ce350d9e80b28e554f))
* **evals:** non-2xx/error responses surface their real status in the latched reason ([87672bb](https://github.com/mikeng-io/nora/commit/87672bbfed9d7fc169cf43acb13d2a9110892cd4))
* **evals:** refuse a dual output-ceiling declaration before dispatch ([7a5bc4b](https://github.com/mikeng-io/nora/commit/7a5bc4b903523e2d8624c0421740f12c89395056))
* **evals:** run budget bounds every dispatch, not just factory clients ([00918e8](https://github.com/mikeng-io/nora/commit/00918e82d75f880c250dc5fe9a201a477d1423b9))
* **evals:** run budget bounds the stream, the spent, and the shape ([51b482b](https://github.com/mikeng-io/nora/commit/51b482ba735cd906245dff147cb68b68af50d7fb))
* **evals:** run budget bounds the wire, not the arguments — transport-level admission ([d17aae1](https://github.com/mikeng-io/nora/commit/d17aae153280bcc44c30bbe27dac432a8686f9b4))
* **evals:** run_budget lives in nora.domain, the layer evals may reach ([364ae27](https://github.com/mikeng-io/nora/commit/364ae275b3e6d48b49565a20a52d0b2f2ef9ec56))
* **evals:** run_budget type annotations pass mypy ([e515262](https://github.com/mikeng-io/nora/commit/e5152623d839d6a75bc0b153cc6cfc4010629d22))
* **evals:** validator in nora.subject.obtain + computer.state_dir seam ([6b187cc](https://github.com/mikeng-io/nora/commit/6b187cc6ab28a121472a3f8a22e72387aa5f4920))

## [7.15.25](https://github.com/mikeng-io/nora/compare/v7.15.24...v7.15.25) (2026-11-06)


### Maintenance

* bring origin/master into docs/root-guides-instructions ([421e5ad](https://github.com/mikeng-io/nora/commit/421e5ad48a84eac9e829ead67d4c8e2100a30fa6))

## [7.15.24](https://github.com/mikeng-io/nora/compare/v7.15.23...v7.15.24) (2026-11-06)


### Maintenance

* bring origin/master into docs/orchestrator-role-and-special-cases ([3a8f920](https://github.com/mikeng-io/nora/commit/3a8f9208f700f23677f1292d4ec1f6049d4e39bf))

## [7.15.23](https://github.com/mikeng-io/nora/compare/v7.15.22...v7.15.23) (2026-11-06)


### Bug Fixes

* **profile:** compute rollup support in one lossless window read ([396a8e6](https://github.com/mikeng-io/nora/commit/396a8e60de9aad9fc7413c4c09f3dcfdfef294da))

## [7.15.22](https://github.com/mikeng-io/nora/compare/v7.15.21...v7.15.22) (2026-11-06)


### Bug Fixes

* **database:** bound Dreamer store demand and remove recurring media rescans ([fa60b56](https://github.com/mikeng-io/nora/commit/fa60b56ff0969c044ab1d098a6ea8fca593ad5c8))

## [7.15.21](https://github.com/mikeng-io/nora/compare/v7.15.20...v7.15.21) (2026-11-06)


### Bug Fixes

* **comprehend:** ground a shown author's person pointer at admission ([3c209eb](https://github.com/mikeng-io/nora/commit/3c209eba442d8aea3c3f03685f71077f7d49ac46))

## [7.15.20](https://github.com/mikeng-io/nora/compare/v7.15.19...v7.15.20) (2026-11-06)


### Bug Fixes

* **ci:** require the selected backend workload before merge ([896c14f](https://github.com/mikeng-io/nora/commit/896c14fdeabe8c56a696a107d1b383a6fac9aae8))
* **ci:** retain hosted capacity and reconcile gate guidance ([e152407](https://github.com/mikeng-io/nora/commit/e15240769f74f612344908ae1fed39e48ca183f9))
* **comprehend:** admit @person handles for emitted rows' authors, not source scope ([6cf40dd](https://github.com/mikeng-io/nora/commit/6cf40dd1cb64991c32ee3eaf0eb0772ee9e0c0cf))

## [7.15.19](https://github.com/mikeng-io/nora/compare/v7.15.18...v7.15.19) (2026-11-06)


### Bug Fixes

* **cognition:** drop the handle-form agenda render pending the format experiment ([26f5a84](https://github.com/mikeng-io/nora/commit/26f5a8401d32c663648c8a71f5b900e69016d48a))
* **cognition:** keep the correction catalogue inside what was shown ([6387ac5](https://github.com/mikeng-io/nora/commit/6387ac5ef462172ea3ea9093c9cd9aa08e4fc8cc))

## [7.15.18](https://github.com/mikeng-io/nora/compare/v7.15.17...v7.15.18) (2026-11-06)


### Bug Fixes

* **memory:** bind custody/completion guards, guard metrics=None ([e93fd56](https://github.com/mikeng-io/nora/commit/e93fd56cf8efcae71fe83f8588e770f1f30d5949))
* **memory:** correction catalogue is emitted rows, plus connected targets ([7b6bf80](https://github.com/mikeng-io/nora/commit/7b6bf80b28b2ad5dc56f1febd7e7e3addf55afd8))
* **memory:** shown-custody at the endpoint, correction custody, retry merges, per-statement refusal ([2aa7eee](https://github.com/mikeng-io/nora/commit/2aa7eee32a9730375c5afea65c211147a9889e85))

## [7.15.17](https://github.com/mikeng-io/nora/compare/v7.15.16...v7.15.17) (2026-11-06)


### Maintenance

* **context:** enforce composed block bodies with a typed boundary ([3069eba](https://github.com/mikeng-io/nora/commit/3069eba2b5b3bea7215a9a3b09a9119ed95ceca2))
* **context:** read composed text in remaining block consumers ([4d269d6](https://github.com/mikeng-io/nora/commit/4d269d6cb079ab18850d8123895e401b5fb557e2))
* **context:** type the operator script body and presence assertions ([20cb34c](https://github.com/mikeng-io/nora/commit/20cb34cb1ea3681b6b358157dd8e10f62d3a8bc4))
* Merge branch 'master' into test/one-context-composer ([c25779b](https://github.com/mikeng-io/nora/commit/c25779bb21369cbb49a08ae078646ce83481ca80))

## [7.15.16](https://github.com/mikeng-io/nora/compare/v7.15.15...v7.15.16) (2026-11-06)


### Features

* **app:** add Mini Nora character study and interactive stage ([265176e](https://github.com/mikeng-io/nora/commit/265176ec221d9cb02d9ee60a98d72cb87c7d3e54))
* **app:** reconstruct Mini Nora hands and wire local expressions ([a36cee3](https://github.com/mikeng-io/nora/commit/a36cee36a86c9c2d4b9447b0202fe1034b599b48))


### Bug Fixes

* **showcase:** allow retry after model load and context failures ([d374477](https://github.com/mikeng-io/nora/commit/d37447780d3990f07b4f3418c108f6fbe7c606b3))
* **showcase:** repair cloth atlas seams and light the studio ([d90a39c](https://github.com/mikeng-io/nora/commit/d90a39c96daaafd0301ab14e5fc05b0dfff25c0c))

## [7.15.15](https://github.com/mikeng-io/nora/compare/v7.15.14...v7.15.15) (2026-11-05)


### Bug Fixes

* **subject:** route the circle seed through deliver.build and declare its seams ([ee49e5c](https://github.com/mikeng-io/nora/commit/ee49e5c672d692cfe098307e4e8f01517ff42a98))

## [7.15.14](https://github.com/mikeng-io/nora/compare/v7.15.13...v7.15.14) (2026-11-05)


### Bug Fixes

* **evals:** dump slash-named cases inside the private evidence root ([327e0b9](https://github.com/mikeng-io/nora/commit/327e0b90ed00cb072006698174579ec384ce93c2))

## [7.15.13](https://github.com/mikeng-io/nora/compare/v7.15.12...v7.15.13) (2026-11-05)


### Bug Fixes

* **memory:** state Orient admission scope and reconcile duplicate endpoints ([9a77de8](https://github.com/mikeng-io/nora/commit/9a77de8134ca93b6a4543f39373539ae92e0b4bb))

## [7.15.12](https://github.com/mikeng-io/nora/compare/v7.15.11...v7.15.12) (2026-11-05)


### Maintenance

* **evals:** grade quoted notice answers against explicit case contracts ([53d988f](https://github.com/mikeng-io/nora/commit/53d988f7f7806fbc87c305d35d912a409ebe0b0b))

## [7.15.11](https://github.com/mikeng-io/nora/compare/v7.15.10...v7.15.11) (2026-11-05)


### Bug Fixes

* **evals:** isolate test evidence and report preparation refusals ([7bd52b5](https://github.com/mikeng-io/nora/commit/7bd52b5fb948acd94e15b978f55d6a3338c7c29c))
* **evals:** persist private run evidence before model dispatch ([7ec895f](https://github.com/mikeng-io/nora/commit/7ec895f4c0e37c5ce794eb556cfad2929a37cdfc))

## [7.15.10](https://github.com/mikeng-io/nora/compare/v7.15.9...v7.15.10) (2026-11-05)


### Bug Fixes

* **cognition:** refuse citations for unrendered agenda items ([3acc9b0](https://github.com/mikeng-io/nora/commit/3acc9b0ed5e17b930d6e4716ff153fce8b46c8b0))
* **memory:** bind readings to rendered agenda source rows ([c7e9c1c](https://github.com/mikeng-io/nora/commit/c7e9c1ccafb786398fe3649b7f3c028a6ecf6fd3))

## [7.15.9](https://github.com/mikeng-io/nora/compare/v7.15.8...v7.15.9) (2026-11-05)


### Bug Fixes

* **doctrine:** leave the decision to reply with the turn's occasion ([8e86f9d](https://github.com/mikeng-io/nora/commit/8e86f9d12c6375bca4fd8c1b9b0e65029ca268c2))

## [7.15.8](https://github.com/mikeng-io/nora/compare/v7.15.7...v7.15.8) (2026-11-05)


### Bug Fixes

* **image:** use GPT Image 2.6 through direct Codex Images API ([31644d3](https://github.com/mikeng-io/nora/commit/31644d3e6e41f73543e7930a0545094045586403))

## [7.15.7](https://github.com/mikeng-io/nora/compare/v7.15.6...v7.15.7) (2026-11-05)


### Bug Fixes

* **doctrine:** allow grounded denial without accepting work ([4904fdf](https://github.com/mikeng-io/nora/commit/4904fdf4b96c724490f41a6999206b921eab7027))
* **doctrine:** carry offered-floor and public silence through to sends ([bbf3000](https://github.com/mikeng-io/nora/commit/bbf3000d4b2dfa1d5f93d53f75c2a315f406d232))
* **doctrine:** correct reaction picker prose after independent review ([85d98d1](https://github.com/mikeng-io/nora/commit/85d98d1ac7755cb7dabac3a76da190590721bed1))
* **doctrine:** preserve uncertainty and actual participation occasions ([3fb0346](https://github.com/mikeng-io/nora/commit/3fb034615be193c97586678a4a79146366a01a25))
* **doctrine:** scope inability answers to the current occasion ([ae82cbf](https://github.com/mikeng-io/nora/commit/ae82cbf6f8ad5c6e62f7bef744fd1149bfe7a685))
* **evals:** bind completed circle checks to delivered result evidence ([b558097](https://github.com/mikeng-io/nora/commit/b5580975f0d4612197a115d4303f09c9ca39a323))
* **evals:** distinguish failed public invocations from silence ([2ef6639](https://github.com/mikeng-io/nora/commit/2ef6639514ada2f3467f670cec80a3fd780bb9d1))
* **evals:** judge confirmed reaction responses without text rows ([e3ea2b2](https://github.com/mikeng-io/nora/commit/e3ea2b2f934adb2aa474a2c415539e7a1ec8b2e1))
* **evals:** retain raw judge votes beside private exchanges ([53b31f4](https://github.com/mikeng-io/nora/commit/53b31f4f355292acc749b39393dabecd9f421263))
* **evals:** show circle suitability judges the admitted evidence ([1ec88a7](https://github.com/mikeng-io/nora/commit/1ec88a79b6b954f5afeda0060260439a889a8f71))


### Doctrine

* align social judgement and accepted work across audiences ([368c4bf](https://github.com/mikeng-io/nora/commit/368c4bfd20d3bf68c4ce658085ea56020db2391b))

## [7.15.6](https://github.com/mikeng-io/nora/compare/v7.15.5...v7.15.6) (2026-11-05)


### Bug Fixes

* **egress:** route confined downloads through shared Smokescreen ([3048293](https://github.com/mikeng-io/nora/commit/3048293d01b91071ee1ebc8a40f15aadd96e70a6))
* **egress:** suppress dependency request diagnostics ([8be57d9](https://github.com/mikeng-io/nora/commit/8be57d9e0c1a3846b9001860f754dc5d21b16a86))
* **security:** isolate downloader credentials and cover the egress module in CI ([2213594](https://github.com/mikeng-io/nora/commit/2213594065ea2d04a48b6045f26cf97783de144f))
* **security:** strip credentials before starting the download namespace ([7fb9982](https://github.com/mikeng-io/nora/commit/7fb9982df3eede92bc9b0c54011d9f91dbba0812))

## [7.15.5](https://github.com/mikeng-io/nora/compare/v7.15.4...v7.15.5) (2026-11-05)


### Maintenance

* **security:** adopt Smokescreen as the shared HTTP egress design ([3659997](https://github.com/mikeng-io/nora/commit/36599970fc5d651b44559d9e45eb353b2510d327))

## [7.15.4](https://github.com/mikeng-io/nora/compare/v7.15.3...v7.15.4) (2026-11-04)


### Security

* **deps:** update reported vulnerable runtime libraries ([fe336ee](https://github.com/mikeng-io/nora/commit/fe336ee3b44b675aec126dbd9513f8d29d7a758f))

## [7.15.3](https://github.com/mikeng-io/nora/compare/v7.15.2...v7.15.3) (2026-11-04)


### Maintenance

* **deploy:** clarify Compose ownership and retire obsolete entry points ([466bd8a](https://github.com/mikeng-io/nora/commit/466bd8a23259ebf30ed25b4cee9bbad650df1f90))

## [7.15.2](https://github.com/mikeng-io/nora/compare/v7.15.1...v7.15.2) (2026-11-04)


### Bug Fixes

* **version:** explain unavailable running build stamps ([b5e4185](https://github.com/mikeng-io/nora/commit/b5e41852fadc7f64043f62b0bcfbf6112a6b8479))

## [7.15.1](https://github.com/mikeng-io/nora/compare/v7.15.0...v7.15.1) (2026-11-04)


### Features

* **version:** compare the running build with public releases ([31d62ee](https://github.com/mikeng-io/nora/commit/31d62eef1a1af0e488601f8d44ccb115b4f5068e))


### Bug Fixes

* **version:** guide upgrade questions through release discovery ([44cd962](https://github.com/mikeng-io/nora/commit/44cd9620763e43a1f8f04e1a32797708d049fd18))
* **version:** retain catalogue discrimination and known history ([380e9df](https://github.com/mikeng-io/nora/commit/380e9df496b9ffd1c9a4f10cf1b09547c24c161d))

## [7.15.0](https://github.com/mikeng-io/nora/compare/v7.14.15...v7.15.0) (2026-11-04)


### Features

* **agent:** add authored reactions and bound shorter video reads ([68c09b7](https://github.com/mikeng-io/nora/commit/68c09b794a29746a7b7589ab791778d02120e081))


### Bug Fixes

* **media:** preserve reaction continuation and automatic read admission ([851c789](https://github.com/mikeng-io/nora/commit/851c789071f130d235eb7ee3260bb1691834dcd3))

## [7.14.15](https://github.com/mikeng-io/nora/compare/v7.14.14...v7.14.15) (2026-11-04)


### Bug Fixes

* **memory:** admit graph writes in the shape the session writes them ([4a6fa8f](https://github.com/mikeng-io/nora/commit/4a6fa8f02d1c71518fbd5b05a5195a2504db6b2f))
* **memory:** keep staged person pointers per relation and keep their ref ([b610374](https://github.com/mikeng-io/nora/commit/b6103742d773d198f1af6ad9aa205fbe6b432f43))

## [7.14.14](https://github.com/mikeng-io/nora/compare/v7.14.13...v7.14.14) (2026-11-03)


### Bug Fixes

* **memory:** keep interrupted model spend unknown ([9c1ddb8](https://github.com/mikeng-io/nora/commit/9c1ddb8246804e3df7bec6ae7e71d75086eac596))
* **memory:** preserve cognition tracing and budget wiring contracts ([d8dd46d](https://github.com/mikeng-io/nora/commit/d8dd46decf99e97354cb1b6fd1c7d9c188c2eaff))
* **memory:** trace historical runs and reserve calls before spending ([b82aa41](https://github.com/mikeng-io/nora/commit/b82aa41c2dd5c43621f7c2150885165fda172166))

## [7.14.13](https://github.com/mikeng-io/nora/compare/v7.14.12...v7.14.13) (2026-11-03)


### Bug Fixes

* **memory:** surface unavailable automatic graph recall ([a15d0dc](https://github.com/mikeng-io/nora/commit/a15d0dc9c304d0a0620c069d9b80933456f70c1e))

## [7.14.12](https://github.com/mikeng-io/nora/compare/v7.14.11...v7.14.12) (2026-11-03)


### Bug Fixes

* **cognition:** Orient writes what a row holds; relevance is judged at read ([ee4d87c](https://github.com/mikeng-io/nora/commit/ee4d87c1b077041c87056f39ef1291e08f4d35c7))
* **cognition:** read each item Orient-first and count memory as a write ([be8d8e3](https://github.com/mikeng-io/nora/commit/be8d8e3bcbac1f1e7cbaf5a53fbcf5e55b21dc59))
* **cognition:** skip a withheld social item instead of failing the whole wake ([6a58119](https://github.com/mikeng-io/nora/commit/6a58119649799800d83787a65da48a834c8b697e))
* **evals:** save span events with each draw's model calls ([06071b7](https://github.com/mikeng-io/nora/commit/06071b7f8849fd49c2210b18c538752300b394af))

## [7.14.11](https://github.com/mikeng-io/nora/compare/v7.14.10...v7.14.11) (2026-11-03)


### Maintenance

* **evals:** anchor six recorded-wake replays for the Orient kind table ([a3d6e75](https://github.com/mikeng-io/nora/commit/a3d6e75cf3a3a17525b82c032c7990aaa55aa7b1))

## [7.14.10](https://github.com/mikeng-io/nora/compare/v7.14.9...v7.14.10) (2026-11-03)


### Bug Fixes

* **cognition:** orient memory writes by kind before notebook actions ([ced7c67](https://github.com/mikeng-io/nora/commit/ced7c67dd7c71212253fc65cb6cb66861cc5c6e3))
* **cognition:** type the restored candidate subgraphs ([e5627a7](https://github.com/mikeng-io/nora/commit/e5627a783343d181a42b7817fd0690ab1c342625))
* **memory:** refuse a Notebook row named as a graph entity kind ([6e6bfea](https://github.com/mikeng-io/nora/commit/6e6bfea24ce4c5e85388138c73893b8af5a90ebc))

## [7.14.9](https://github.com/mikeng-io/nora/compare/v7.14.8...v7.14.9) (2026-11-03)


### Maintenance

* **release:** re-anchor the bridge stamp mutation to the batched tree reads ([353de94](https://github.com/mikeng-io/nora/commit/353de94f88f69e1d8e2cb8991dd382b1f328f053))

## [7.14.8](https://github.com/mikeng-io/nora/compare/v7.14.7...v7.14.8) (2026-11-03)


### Performance

* **release:** read a commit's bridge inputs through one batched git process ([b0ef43e](https://github.com/mikeng-io/nora/commit/b0ef43ed1d377d1d8ab9632ffc33c8965a5e11bf))

## [7.14.7](https://github.com/mikeng-io/nora/compare/v7.14.6...v7.14.7) (2026-11-03)


### Features

* **cognition:** one read surface for live and historical sessions ([cb62c2c](https://github.com/mikeng-io/nora/commit/cb62c2c51444d0478be4ca5c89cd6588844f7820))


### Bug Fixes

* **cognition:** real as-of bound, evidence custody, and routing parity for the one read surface ([e8345b6](https://github.com/mikeng-io/nora/commit/e8345b63b3296ea6c96c32c568fe6bca97537508))
* **cognition:** screen native person inputs and cite rendered transcript text ([a2b22ec](https://github.com/mikeng-io/nora/commit/a2b22ec161f92ab9f0f384a958f78778ec8119d7))

## [7.14.6](https://github.com/mikeng-io/nora/compare/v7.14.5...v7.14.6) (2026-11-02)


### Bug Fixes

* **bridges:** keep idle stream reads below the Redis socket deadline ([1f2d96f](https://github.com/mikeng-io/nora/commit/1f2d96f3d71e054170807da218b78f0a10b436c4))

## [7.14.5](https://github.com/mikeng-io/nora/compare/v7.14.4...v7.14.5) (2026-11-02)


### Bug Fixes

* **discord:** refuse unresolved bridge identities at startup ([a9b08f0](https://github.com/mikeng-io/nora/commit/a9b08f0d52ecf5f703b927a2b9c0b31114dd9333))

## [7.14.4](https://github.com/mikeng-io/nora/compare/v7.14.3...v7.14.4) (2026-11-02)


### Features

* **observations:** project artifact fields, contacts, scheduled events and multi-post native ids ([9ae2e7e](https://github.com/mikeng-io/nora/commit/9ae2e7e57bc1dcacbd6b497a08ae92f4ee262c60))


### Bug Fixes

* **platform:** complete artifact projection and multi-post native-id flow ([8900ac2](https://github.com/mikeng-io/nora/commit/8900ac21c137c7bdcf26308fccc9cc579a4ae55f))
* **platforms:** bind artifact names and retain honest partial-send outcomes ([31f5640](https://github.com/mikeng-io/nora/commit/31f5640bb9bcbec52194d307298d3b7f59373f2f))
* **platforms:** bind event counts to native field presence ([51d450a](https://github.com/mikeng-io/nora/commit/51d450acdef6d7dd59389fd809a07ff94664600f))
* **platforms:** declare native reference columns outside blob custody ([aa6ba59](https://github.com/mikeng-io/nora/commit/aa6ba5927deaf0d2871084e5097c140510eb3cde))
* **platforms:** keep contact values and event guests in retained state ([26e5036](https://github.com/mikeng-io/nora/commit/26e5036d9a259186e72bd430da14ad5c426902f5))
* **platforms:** preserve Signal contact fields in retained summaries ([2cd1040](https://github.com/mikeng-io/nora/commit/2cd1040f586ca04e9e82576294da5545c43e1999))
* **platforms:** repair artifact projection, event lifecycle and multi-post identity ([11ad35c](https://github.com/mikeng-io/nora/commit/11ad35c82474c1b362557b35b0532c70f4ff62f7))
* **platforms:** report bounded contact field omissions ([7845848](https://github.com/mikeng-io/nora/commit/784584871e9bd73327c335cfa3258010d5fe7814))
* **platforms:** satisfy artifact lint and narrow cache lookup failure ([2d494f3](https://github.com/mikeng-io/nora/commit/2d494f37ff5c2494adca4a29feaa81243eefd771))

## [7.14.3](https://github.com/mikeng-io/nora/compare/v7.14.2...v7.14.3) (2026-11-02)


### Bug Fixes

* **memory:** canonicalize source digests across process restarts ([bfcc3a1](https://github.com/mikeng-io/nora/commit/bfcc3a1675a068c71369c62f410b80d3c10873e6))
* **release:** exclude agent config and generated wiki paths ([4f0b817](https://github.com/mikeng-io/nora/commit/4f0b8179ec6326c06e0de674c16f1229bc37f29c))
* **release:** exclude changes confined to non-runtime paths ([8d96581](https://github.com/mikeng-io/nora/commit/8d96581730c11ca7637644dd4824b5b367b7a96d))

## [7.14.2](https://github.com/mikeng-io/nora/compare/v7.14.1...v7.14.2) (2026-11-02)


### Bug Fixes

* **build:** admit the versioned bridge recipes for artifact reuse ([cc18ac3](https://github.com/mikeng-io/nora/commit/cc18ac363443737eff48c6e0caba599182589637))
* **obs:** correlate deferred work and require deployment identity ([5feb854](https://github.com/mikeng-io/nora/commit/5feb854bc8f327cee6d9d1059f2eb2cf3d3bdaed))
* **obs:** restore readable AI threads and bridge failure visibility ([ca0d22d](https://github.com/mikeng-io/nora/commit/ca0d22d4d69a5bb9521f85658edb2c21632255e6))

## [7.14.1](https://github.com/mikeng-io/nora/compare/v7.14.0...v7.14.1) (2026-11-02)


### Maintenance

* **db:** distinguish server maintenance from leaked clients ([e30e976](https://github.com/mikeng-io/nora/commit/e30e97667f6e6929d89f6f4c9d52312496a02462))
* **db:** expose composition cleanup to imported config consumers ([c543fc6](https://github.com/mikeng-io/nora/commit/c543fc6b6e7b60396d499717f5794b6ff2cab15f))
* **db:** reset migrated module databases between ordinary cases ([32e33c4](https://github.com/mikeng-io/nora/commit/32e33c41fe4626d4b097d7adce0ef55a72183f04))
* **db:** retain owning loops through lazy fixture cleanup ([fc67a25](https://github.com/mikeng-io/nora/commit/fc67a25d25eec808c3ae22cc6c4bc4c28156a8e1))

## [7.14.0](https://github.com/mikeng-io/nora/compare/v7.13.25...v7.14.0) (2026-11-02)


### Features

* the chronological unified-memory backfill driver ([9607b02](https://github.com/mikeng-io/nora/commit/9607b02685d06cb98c24a8a90b4442d910e9646f))


### Bug Fixes

* **memory:** isolate historical views and bind backfill progress to source inputs ([5e514f6](https://github.com/mikeng-io/nora/commit/5e514f60b1a18315c38222ac9387ac57d2fb8c56))
* **memory:** keep historical checks aligned with exact input receipts ([71f7c35](https://github.com/mikeng-io/nora/commit/71f7c35d02f828865b0d4e820908143616ab4900))
* **memory:** satisfy backfill lint and type contracts ([56f1cf0](https://github.com/mikeng-io/nora/commit/56f1cf09b4b857b3f6ad9fa3ce36a68473c43c9f))
* unified backfill repair — withdrawal, future-state leaks, bounds, receipts, isolation, catch-up gate ([85b81e7](https://github.com/mikeng-io/nora/commit/85b81e73b22d117c9c7684474a7beb6c6a10dedc))
* unified backfill round-3 — still-open selection, invoked-work receipts, deadline enclosure, load withhold ([77d6148](https://github.com/mikeng-io/nora/commit/77d6148abad85ae42bf6c2481d7d7f36f3c1902d))

## [7.13.25](https://github.com/mikeng-io/nora/compare/v7.13.24...v7.13.25) (2026-11-02)


### Maintenance

* **computer:** clarify baseline and record scope amendments ([ffa8332](https://github.com/mikeng-io/nora/commit/ffa8332e693ecc5f5306fce4a86234647ee4042e))
* **computer:** define scoped VMs and anonymous browser acceptance ([2d49124](https://github.com/mikeng-io/nora/commit/2d49124e960ecc6e02e94d32fbbf6f3975819aa0))

## [7.13.24](https://github.com/mikeng-io/nora/compare/v7.13.23...v7.13.24) (2026-11-02)


### Bug Fixes

* **bridges:** preserve Discord send identity and validate regression requests ([f91bf8c](https://github.com/mikeng-io/nora/commit/f91bf8c7bf764472809c4008e0acbcffe41f70c8))
* **delivery:** land the platform's own message id on the audited own row ([009dcc9](https://github.com/mikeng-io/nora/commit/009dcc9a72be9895a97a8a635b1b0acb2bf755a1))

## [7.13.23](https://github.com/mikeng-io/nora/compare/v7.13.22...v7.13.23) (2026-11-02)


### Bug Fixes

* **bridge:** keep bound facade sessions owned by the root adapter ([5ff3bca](https://github.com/mikeng-io/nora/commit/5ff3bcac0e91f03c5dbcfc566ec7505e2d6fa0f9))

## [7.13.22](https://github.com/mikeng-io/nora/compare/v7.13.21...v7.13.22) (2026-11-02)


### Maintenance

* **roadmap:** connect capability planning to skills and retire Engineering ([2422fcb](https://github.com/mikeng-io/nora/commit/2422fcb63d95f7921086f34d10f6a0cff2a79325))
* **roadmap:** keep Engineering retirement within planning scope ([1a454ab](https://github.com/mikeng-io/nora/commit/1a454ab67ca21fd0d8eef16824dfdff3226a0447))
* **roadmap:** satisfy skill length and historical vocabulary readers ([f54cf01](https://github.com/mikeng-io/nora/commit/f54cf0132eef964dcc11fad92c0fca4f363a20d9))

## [7.13.21](https://github.com/mikeng-io/nora/compare/v7.13.20...v7.13.21) (2026-11-02)


### Bug Fixes

* **bridges:** converge custody grammar on instagram and bound signal PUT ([09298b0](https://github.com/mikeng-io/nora/commit/09298b0a253f07c0976682d4994fde0d77c04165))
* **bridges:** let signal bridge sends carry attachments and decoration ([e0cb1da](https://github.com/mikeng-io/nora/commit/e0cb1daaf8e4bb7bd07ad82c5bce8176ce237939))

## [7.13.20](https://github.com/mikeng-io/nora/compare/v7.13.19...v7.13.20) (2026-11-02)


### Maintenance

* **agents:** inspect scanner findings before merging ([bafdf41](https://github.com/mikeng-io/nora/commit/bafdf4139258759527af68e23c0371d76b9e38bd))
* **agents:** keep scanner triage within skill size limit ([cbdcdbc](https://github.com/mikeng-io/nora/commit/cbdcdbc76ec7a0a2286a2be45c17b3aec1c44b8c))
* **agents:** leave ordinary deployment to the automatic pipeline ([63e002f](https://github.com/mikeng-io/nora/commit/63e002f64bf6ef506631fcef34a87726fa78f4ad))

## [7.13.19](https://github.com/mikeng-io/nora/compare/v7.13.18...v7.13.19) (2026-11-02)


### Maintenance

* **assets:** anchor Mini Nora cinematic social artwork ([3b9f6de](https://github.com/mikeng-io/nora/commit/3b9f6dee58a6d02ce47a9664614e6061c98dcde2))

## [7.13.18](https://github.com/mikeng-io/nora/compare/v7.13.17...v7.13.18) (2026-11-02)


### Features

* **cognition:** shared cognitive state with resolved act identity and fire-time recheck ([208b3cb](https://github.com/mikeng-io/nora/commit/208b3cbc06f4f34ad3bd3ddafd2856f62ad7df0e))


### Bug Fixes

* **cognition:** Engagement decision_conclude producer, successful-record-only materialization, save-before-dispatch ([b0381c6](https://github.com/mikeng-io/nora/commit/b0381c6899da1bb4481aaf1781d3a9596babf0a5))
* **cognition:** R2 readback repairs — disclosure parity, record-only debrief, unit arbitration, delivered facts, filtered fact read, resolved conclusion sources ([4565517](https://github.com/mikeng-io/nora/commit/45655177b266b2f5658aed073cc972fadea22177))
* **cognition:** bound current facts and preserve source disclosure ([dbe39bf](https://github.com/mikeng-io/nora/commit/dbe39bfd34d85aec38e6e0e8a1c9632420db4691))
* **cognition:** decision_conclude sources RESOLVE against the Record, not parse ([beab1ef](https://github.com/mikeng-io/nora/commit/beab1ef04362a57abe31bbf23495113f466bf1d5))
* **cognition:** delivered_subject contract parity + native source-resolution test + spec source contract ([7972e76](https://github.com/mikeng-io/nora/commit/7972e76346dd51ef9c87cef3be753a33612c642c))
* **cognition:** findings render source/bears_on; sections gate independently; Record keeps proposal fields + turn handle; unresolved honors item disclosure ([b15b356](https://github.com/mikeng-io/nora/commit/b15b3566c17293b2a85452181d56de51f00a80a3))
* **cognition:** preserve faithful updates and queued turn release ([6887536](https://github.com/mikeng-io/nora/commit/6887536a16c99b2d9528b57c85b08a877e4a5afa))
* **cognition:** preserve shared fact identity and rendering evidence ([a56b593](https://github.com/mikeng-io/nora/commit/a56b593c91dee8a59929d5aa136f77fa7a405f71))
* **cognition:** resolve explicit writes against the canonical unit ([f4771d5](https://github.com/mikeng-io/nora/commit/f4771d54c8a3df4b0e257b74b371bc6f3e9ee1eb))
* **cognition:** save-before-dispatch ordering + successful-record-only materialization ([b7ee548](https://github.com/mikeng-io/nora/commit/b7ee5481ca556a11423f7351352464cb7a0d0e9e))
* **cognition:** shared-state R1 verification repairs — delivered-fact reads, cross-room arbitration, real disclosure ([6e7c74d](https://github.com/mikeng-io/nora/commit/6e7c74d8fb7477134504b6f56b793080f11bd87b))
* **cognition:** shared-state rework for Codex R1 — disclosure, identity, atomic batch, delivered facts ([406801f](https://github.com/mikeng-io/nora/commit/406801f69423090989804588f1cc77b54106e778))
* **cognition:** state when to record a settled choice ([054e1ec](https://github.com/mikeng-io/nora/commit/054e1ecf9119248cca2f7500d200eee3c120bed0))
* **cognition:** structural current-fact projection + canonical source gates + keyed delivered check ([1177939](https://github.com/mikeng-io/nora/commit/11779396179ec815698b97adb6177d7213cd2566))
* **cognition:** turn-Record conclusions, durable unresolved, faithful debrief, in-lock cross-room arbitration ([8fe5f03](https://github.com/mikeng-io/nora/commit/8fe5f031f102912805d03ec017e794bded84dfbe))
* **cognition:** turn-fact read is a rare-fact projection, not a lifetime scan ([0cf9fb2](https://github.com/mikeng-io/nora/commit/0cf9fb224fb542d36d3e641cc2d06984f02490b1))
* **cognition:** wired shared-read failure stays record-only; no-change revise is content-idempotent ([9b76302](https://github.com/mikeng-io/nora/commit/9b76302e6337096f345f4b9cef1f6cbbf5f3e261))
* **db:** chain proactive subject index after bridge revision widening ([2f5e632](https://github.com/mikeng-io/nora/commit/2f5e63261f7e4f1a3f185b02ea0e602d9842acce))
* **evals:** preserve the implicit Signal transport default ([1ccc329](https://github.com/mikeng-io/nora/commit/1ccc329a3949a2aad26c2580a3800d7c769f345e))
* **evals:** preserve unit projection checks for withheld entries ([9326f23](https://github.com/mikeng-io/nora/commit/9326f2340f08e64b8361b1dbbd488a4a6675b608))
* **standing:** cite every retained option line ([95a6231](https://github.com/mikeng-io/nora/commit/95a62311566d72453b3a294450de9337752dde2d))
* **standing:** consolidate on one standing block updated after each loop ([9786d8a](https://github.com/mikeng-io/nora/commit/9786d8a4af2d9a7aaa09d7adc2421f26d2831dc4))
* **standing:** declare unit output scope on the updater call ([b36b108](https://github.com/mikeng-io/nora/commit/b36b1083d9693d40903ecde47f298c3b99ed427b))
* **standing:** finish the unit-fold contract — settled lifecycle, provenance, source gates ([db55c6b](https://github.com/mikeng-io/nora/commit/db55c6b7859083241f62c6c05aa5bb582843fab0))
* **standing:** ground the updater example in recorded facts ([dd15beb](https://github.com/mikeng-io/nora/commit/dd15bebbfc63f64114c3f7d56e990e4bb2dbd14d))
* **standing:** preserve batch targets and unresolved source gates ([d94ecf1](https://github.com/mikeng-io/nora/commit/d94ecf15cc880c2a82d47ce6b04872a3b79986e2))
* **standing:** preserve notebook inventory and current act lifecycle ([0d15b81](https://github.com/mikeng-io/nora/commit/0d15b816335f8f446b00961cf7db7fc71068ca78))
* **standing:** project pending reminder rows once ([49afa3d](https://github.com/mikeng-io/nora/commit/49afa3d41f2e96e444f67d330ccef6a72e557b0b))
* **standing:** real contract conformance for the unit fold and record input ([92c17b5](https://github.com/mikeng-io/nora/commit/92c17b5cc6eafcfb09972a35dc3b46c55373ca0b))
* **standing:** require unit entries from the automatic updater ([f14c3df](https://github.com/mikeng-io/nora/commit/f14c3df68b836eeb5ab6e4964de9400c30b62e7b))
* **standing:** retain settled outcomes and align proactive coverage ([485ec27](https://github.com/mikeng-io/nora/commit/485ec27553a31ce91c72bd3e0488d225460694f8))
* **standing:** retain the unit provenance of native Cognition activity ([882adc1](https://github.com/mikeng-io/nora/commit/882adc10c2762237b6e8aa8aa36d1af7f89ee041))
* **standing:** unit-scoped fold, preserved fields, complete record input ([61ab7fb](https://github.com/mikeng-io/nora/commit/61ab7fb3de8a283f1418c2234b7cbf0c8b06942e))

## [7.13.17](https://github.com/mikeng-io/nora/compare/v7.13.16...v7.13.17) (2026-11-02)


### Bug Fixes

* **ci:** restore allowlisted setup-buildx pin for release images ([9562cbb](https://github.com/mikeng-io/nora/commit/9562cbb57a6d5b829c76565ec0fcfbf67a1137fe))

## [7.13.16](https://github.com/mikeng-io/nora/compare/v7.13.15...v7.13.16) (2026-11-02)


### Features

* **bridges:** capture typed platform observations for signal and discord ([509e311](https://github.com/mikeng-io/nora/commit/509e311b931c28792ef12cdf9b0a93d72d48f770))
* **observations:** model-safe read-model completion ([b3f169d](https://github.com/mikeng-io/nora/commit/b3f169d98a5bc731e22ee2c7506747892fd42b21))
* **observations:** model-safe reads, task tools, durable ingest ([dfea625](https://github.com/mikeng-io/nora/commit/dfea62566f660b64644128faad3f8617e308d48f))
* **observations:** typed evidence end to end ([b3c1ce6](https://github.com/mikeng-io/nora/commit/b3c1ce6d001154e42a452ecfc82c30899f727d9c))
* **platforms:** native observation capture for whatsapp and instagram bridges ([d3086a5](https://github.com/mikeng-io/nora/commit/d3086a576101521417001984653d34926890cc32))
* **platforms:** retain authors on timestamp-addressed observation targets ([38b4a15](https://github.com/mikeng-io/nora/commit/38b4a157f1382f2002308cb0036aa7480cfecfbe))
* **platforms:** typed observation foundation and v2 envelope contract ([f8b17ba](https://github.com/mikeng-io/nora/commit/f8b17ba7f6f3c09ced9314647d1aab7fdc78b741))


### Bug Fixes

* **bridge:** durable observation ingest across sidecar, silent and replay paths ([64f708f](https://github.com/mikeng-io/nora/commit/64f708ff49df90cc9fae3f2d9e69915bae889d0a))
* **bridges:** retain new snapshot components alongside unchanged members ([0fa3fe5](https://github.com/mikeng-io/nora/commit/0fa3fe55fc2c60653d40662c83338d7d249c9da9))
* **ci:** allow full contract readers to finish within bounded timeout ([5cbc96e](https://github.com/mikeng-io/nora/commit/5cbc96ee10fed11715074ac93e77cc29e45d6680))
* **discord:** poll SDK mapping and thread observation scope ([18e372d](https://github.com/mikeng-io/nora/commit/18e372d96bcc41c5f372b32ffc84288fd1e37d81))
* **evals:** restore the Record stores consumed by routing tools ([5e0c09c](https://github.com/mikeng-io/nora/commit/5e0c09c9d45def9424620afe0d8beb8f74a89406))
* **instagram-bridge:** partial member coverage, correct wire/fixture shapes ([93a1236](https://github.com/mikeng-io/nora/commit/93a12364db3535af7bdf270d772c4d2732282e71))
* **observations:** bind current state clocks and revisions to applied evidence ([db578e3](https://github.com/mikeng-io/nora/commit/db578e387d40e87507e0dc0b00232254958572b5))
* **observations:** close metadata storage gate on fixtures, callers and custody ([6e22267](https://github.com/mikeng-io/nora/commit/6e222675df196f7a3349aa7696ebc3f888d2ada6))
* **observations:** close source reference projection and scope ambiguities ([c1f9cfc](https://github.com/mikeng-io/nora/commit/c1f9cfce7c7573e7761f7c5930a6557b36f6c6a8))
* **observations:** close the metadata cluster's runtime and eval parity gaps ([233e059](https://github.com/mikeng-io/nora/commit/233e0596289aea4812ec02d1620a2bb095dfb917))
* **observations:** complete retained source scope and lifecycle validation ([b2799db](https://github.com/mikeng-io/nora/commit/b2799dbefe3c7ed73d306d291d09224494464ef1))
* **observations:** execute bounded reaction union and retain honest coverage ([effe872](https://github.com/mikeng-io/nora/commit/effe872de034358fe0c04246dddc8849798e78ad))
* **observations:** honor covered-set snapshots and project current truth ([7985362](https://github.com/mikeng-io/nora/commit/7985362dab5e7e9bb0644c0911e02627a83070ce))
* **observations:** merge co-delivered utterance into the one source obligation ([8b7720d](https://github.com/mikeng-io/nora/commit/8b7720dd280117273b89dcacb37bdff9c1154bea))
* **observations:** normalize voter selections and complete domain guards ([76039e7](https://github.com/mikeng-io/nora/commit/76039e74d410fd91f1ced40ba256e0eccf0efa1c))
* **observations:** preserve delivery links independently of affected targets ([1032ede](https://github.com/mikeng-io/nora/commit/1032ede419b59cc477aa868d7d973f213bb7d58c))
* **observations:** preserve source identities and authorized room bindings ([0fb89af](https://github.com/mikeng-io/nora/commit/0fb89af76037e2d02f555f8577568eee73cf979e))
* **observations:** project room source references without raw ids ([b0e7a7e](https://github.com/mikeng-io/nora/commit/b0e7a7ee52402a3bdf6eec228ea99816f9e9ed9e))
* **observations:** relink retained targets inside edit transactions ([b609cb5](https://github.com/mikeng-io/nora/commit/b609cb5534b2a11e359b8c9fd81d0765912d2dcc))
* **observations:** render target file handles and preserve context contracts ([d149f7d](https://github.com/mikeng-io/nora/commit/d149f7d4d3e3aea2283215f4184280683174df28))
* **observations:** resolve affected-message context for source events ([b31ac32](https://github.com/mikeng-io/nora/commit/b31ac3227029532980b9ce2cfd22f14b3c94c9a3))
* **observations:** resolve targets without truncating uniqueness evidence ([eae4a89](https://github.com/mikeng-io/nora/commit/eae4a89c1cc30ce9a31cf42e35cf9f53982a278c))
* **observations:** retain matter-linked source objects past the recency page ([75bda57](https://github.com/mikeng-io/nora/commit/75bda57352469f50d265f2fd4fba8a3287985abf))
* **observations:** scope affected-message reads and explain source evidence ([37ae102](https://github.com/mikeng-io/nora/commit/37ae1023ba2be3922779d74db70957b74c132792))
* **observations:** transition-identity ambiguity, IG media multiplicity, bound secret reads ([c25b0ad](https://github.com/mikeng-io/nora/commit/c25b0ad0e20fd2d0b5cd02c86a0671fb7918ed82))
* **observations:** type integrated read boundaries and refresh capture coverage ([8396018](https://github.com/mikeng-io/nora/commit/8396018a8068a4d79a5b6b76b01f1e579e41df89))
* **observations:** union recorded reaction state across both stores ([697eba7](https://github.com/mikeng-io/nora/commit/697eba764ad560c0ee6f9bd41cad5002b8c1cc29))
* **platforms:** complete metadata tool contracts and presentation ownership ([6552e0d](https://github.com/mikeng-io/nora/commit/6552e0d3259a5883a481588b6b834368b1f4ec93))
* **platforms:** finish tool spec and rebase closeout regression guards ([1acf335](https://github.com/mikeng-io/nora/commit/1acf3351ca40aa511436109a365bc641aa96b9f3))
* **tools:** keep the group-name catalogue hint within budget ([5f2a640](https://github.com/mikeng-io/nora/commit/5f2a64041436d6c05f970aecd50847559f49b4b5))
* **tools:** name group changes in the room-state catalogue ([eb6ac36](https://github.com/mikeng-io/nora/commit/eb6ac36dd42aa0d0079c6d213faa1888cf422d2c))

## [7.13.15](https://github.com/mikeng-io/nora/compare/v7.13.14...v7.13.15) (2026-11-02)


### Maintenance

* **memory:** clarify clearing and measured evaluation limits ([913d620](https://github.com/mikeng-io/nora/commit/913d6208bf333bb9ee2a456b1d3dffac97dc7c2c))
* **unified-memory:** record 2026-11-02 delivery snapshot and F3/F4 dispositions ([8f162a4](https://github.com/mikeng-io/nora/commit/8f162a46106eb7b83129518efbe801e0a2262e37))

## [7.13.14](https://github.com/mikeng-io/nora/compare/v7.13.13...v7.13.14) (2026-11-01)


### Bug Fixes

* **gate:** classify canonical agent skill links as documentation ([5bcf122](https://github.com/mikeng-io/nora/commit/5bcf122ef781d4f1f0013ead258cb32e482ea68e))

## [7.13.13](https://github.com/mikeng-io/nora/compare/v7.13.12...v7.13.13) (2026-11-01)


### Features

* **cognition:** write typed Profile accounts from the unified session ([8629ffa](https://github.com/mikeng-io/nora/commit/8629ffa45727141da50f8a122c79b1de4f62176b))


### Bug Fixes

* **cognition:** bind the shown account to what the session was shown ([8a655b3](https://github.com/mikeng-io/nora/commit/8a655b376d1ef624b2cc4216ea6fd7716780476f))
* **profile:** preserve writer ownership and revision provenance ([7aae2a1](https://github.com/mikeng-io/nora/commit/7aae2a12c6f883d85d74f3dc9adef4367be49ddb))

## [7.13.12](https://github.com/mikeng-io/nora/compare/v7.13.11...v7.13.12) (2026-11-01)


### Maintenance

* **engineering:** bind review and closure to the agreed scope ([1feecb0](https://github.com/mikeng-io/nora/commit/1feecb03c51d4124dcc87835124f24fb359378d1))

## [7.13.11](https://github.com/mikeng-io/nora/compare/v7.13.10...v7.13.11) (2026-11-01)


### Maintenance

* **platforms:** declare Standing reuse in the Cognition occasion ([c59fef0](https://github.com/mikeng-io/nora/commit/c59fef0ff1c25811a4f42c2b60ab655aed85ba14))
* **platforms:** use transcript and Standing for observation continuity ([f7c8621](https://github.com/mikeng-io/nora/commit/f7c8621106ee1c00a65b0688617f95455dc05353))

## [7.13.10](https://github.com/mikeng-io/nora/compare/v7.13.9...v7.13.10) (2026-11-01)


### Maintenance

* **test:** make iteration commands select current changes ([9aff1d6](https://github.com/mikeng-io/nora/commit/9aff1d6a4f7e7e1c0eb94b127e56c47006549ba6))
* **tooling:** keep incremental test guidance within skill limit ([537625b](https://github.com/mikeng-io/nora/commit/537625b6614641904622720bd02e28d7ad41c9c0))
* **tooling:** skip make command cases when make is unavailable ([25c1a30](https://github.com/mikeng-io/nora/commit/25c1a30e4dfc24784d8640e2d7912d2f55979c6d))

## [7.13.9](https://github.com/mikeng-io/nora/compare/v7.13.8...v7.13.9) (2026-11-01)


### Security

* **deps:** bump @azure/msal-node ([509704f](https://github.com/mikeng-io/nora/commit/509704f29dd3fd0d9d6f6c05e406eb45f65466cd))
* **deps:** bump moghtech/komodo-periphery ([3387149](https://github.com/mikeng-io/nora/commit/338714996402e8a3bdac8eab9a4b167662b9d9e4))
* **deps:** bump the uv-security group across 2 directories with 2 updates ([b3b20b7](https://github.com/mikeng-io/nora/commit/b3b20b76a1e4a7fbb22d60646ef3a1f17efa7262))

## [7.13.8](https://github.com/mikeng-io/nora/compare/v7.13.7...v7.13.8) (2026-11-01)


### Bug Fixes

* **cognition:** carry shown associations through the Register boundary, receipt revisions ([7321ba4](https://github.com/mikeng-io/nora/commit/7321ba41f15b0c654faac8792b231c0f7c3abf28))
* **cognition:** shown keys from emitted rows, not prose; empty associations clear links ([2d0951c](https://github.com/mikeng-io/nora/commit/2d0951c8e7f38e9b66d393aac9668b89b74d423c))
* **cognition:** the wake preview admits only keys the renderer emitted ([4473499](https://github.com/mikeng-io/nora/commit/4473499bee891db5173de5be8b79ac7c491386bb))
* **memory:** avoid orphan entity staging during event relinking ([581c381](https://github.com/mikeng-io/nora/commit/581c381636a4b91a5feea700326dfda03e5afe10))
* **memory:** make explicit Register associations authoritative ([8d68e49](https://github.com/mikeng-io/nora/commit/8d68e49219c052e4032e2d136fd14af07dc61ada))
* **register:** carry the session's admitted association through Register writes ([164005c](https://github.com/mikeng-io/nora/commit/164005c94968a3c51bc52bd9449e6fef0108501d))

## [7.13.7](https://github.com/mikeng-io/nora/compare/v7.13.6...v7.13.7) (2026-11-01)


### Bug Fixes

* **bridges:** preserve projection revision width during durable handoff ([9ce8f42](https://github.com/mikeng-io/nora/commit/9ce8f42d9bd4f17ba207ed73ba36f20b4610c1e3))
* **whatsapp:** stop handled bridge responses falling through to 404 ([74d1560](https://github.com/mikeng-io/nora/commit/74d1560f08965e406f359a0f25b57ac6fd8314f0))

## [7.13.6](https://github.com/mikeng-io/nora/compare/v7.13.5...v7.13.6) (2026-11-01)


### Bug Fixes

* **signoz:** promote declared log levels to native severity in the ingester ([45ba63a](https://github.com/mikeng-io/nora/commit/45ba63a24d65602eb8f6c21ead7684caf20f0004))
* **signoz:** promote declared log levels to native severity in the ingester ([667fd93](https://github.com/mikeng-io/nora/commit/667fd938350174a976b34a3ff3cfd741a252a2e8))

## [7.13.5](https://github.com/mikeng-io/nora/compare/v7.13.4...v7.13.5) (2026-11-01)


### Features

* **record:** show recorded reaction state on transcript targets ([1714914](https://github.com/mikeng-io/nora/commit/17149148630e76bae6a587bda3b6d0f4237304af))


### Bug Fixes

* **record:** bound reaction reads, budget their annotation, mark coverage ([8f2b09f](https://github.com/mikeng-io/nora/commit/8f2b09f13ebdc2cd4bbd121062f8b1f4a35d9485))
* **record:** read reaction state from one database snapshot ([55b3f16](https://github.com/mikeng-io/nora/commit/55b3f1659f58af38ee060f7f1b83925895296852))

## [7.13.4](https://github.com/mikeng-io/nora/compare/v7.13.3...v7.13.4) (2026-11-01)


### Bug Fixes

* **release:** accept the complete pre-bridge predecessor bundle ([efe8525](https://github.com/mikeng-io/nora/commit/efe85250e41082a1d87eefc31ad834b7c09d17e6))

## [7.13.3](https://github.com/mikeng-io/nora/compare/v7.13.2...v7.13.3) (2026-10-31)


### Maintenance

* **db:** reuse isolated record databases in media and tool tests ([2ebd5f3](https://github.com/mikeng-io/nora/commit/2ebd5f37313ab8c15cca93894d9b9e11b77a25d5))

## [7.13.2](https://github.com/mikeng-io/nora/compare/v7.13.1...v7.13.2) (2026-10-31)


### Bug Fixes

* **gate:** bound directory and PATH inputs before reusing acceptance ([6819150](https://github.com/mikeng-io/nora/commit/6819150400a62a2dad05cf7d7e3b2f795528d84e))
* **gate:** canonicalize Docker mounts in receipt context ([dda3239](https://github.com/mikeng-io/nora/commit/dda3239bb4218cebf2c57a349569856fdaeadb40))
* **gate:** preserve path identity and bound receipt lookups ([1705796](https://github.com/mikeng-io/nora/commit/1705796f5091633f4739b3ebcc2a1c0c54a119a7))
* **gate:** reuse exact local acceptance and narrow document selection ([f9ce8ff](https://github.com/mikeng-io/nora/commit/f9ce8ffee97b67d6caeed19d384397d1f9ff8063))

## [7.13.1](https://github.com/mikeng-io/nora/compare/v7.13.0...v7.13.1) (2026-10-31)


### Maintenance

* **ci:** keep database reuse consumers on one worker ([a56f8db](https://github.com/mikeng-io/nora/commit/a56f8dbe62614d6b2f5a12d825a124558693b8dc))
* **gate:** allow catalogue collection during an admitted run ([ce52543](https://github.com/mikeng-io/nora/commit/ce525433ced8f7ff788e707573d122f22a26dbc4))
* **gate:** anchor timing selection to the checkout ([6c62403](https://github.com/mikeng-io/nora/commit/6c62403711da4f60b8bd68c0f16b4f94a0e96224))
* **gate:** serialize local pytest jobs and isolate timing phases ([dbcb74f](https://github.com/mikeng-io/nora/commit/dbcb74fed020dfa294d8b20912feb745db4413d1))
* **infra:** reuse migrated module databases and group fixture consumers ([b75243b](https://github.com/mikeng-io/nora/commit/b75243b4307232f2fac121686693d8c870fb6061))
* restore logging state and align revision test clocks ([746ce4c](https://github.com/mikeng-io/nora/commit/746ce4c3b2a9d61b93e919fc68a3bd500c5a1686))

## [7.13.0](https://github.com/mikeng-io/nora/compare/v7.12.3...v7.13.0) (2026-10-31)


### Features

* **bridges:** preserve platform handoff across application releases ([c711aca](https://github.com/mikeng-io/nora/commit/c711aca3c644f86b8125bf32d959bc15686f5ce6))


### Bug Fixes

* **bridges:** confine custody reads and bound error surfaces ([f29189a](https://github.com/mikeng-io/nora/commit/f29189a375f8f56333108bd1dfee6ff5ee2c8fa1))
* **bridges:** expose producer counters to the active collector ([4268017](https://github.com/mikeng-io/nora/commit/426801725ac1f9e347ce9628d5f19067a22df73f))
* **bridges:** keep admission projections owner-only ([9c040ce](https://github.com/mikeng-io/nora/commit/9c040ce726a008ba2537e5eb339e5edf4f1bd2ac))
* **bridges:** preserve adapter fake behavior and validation contracts ([146ca50](https://github.com/mikeng-io/nora/commit/146ca50ec36d381c4195c035b1cb6a2491bae040))
* **bridges:** preserve deferred ownership and capture provenance ([b7dacff](https://github.com/mikeng-io/nora/commit/b7dacff600a1f155b7c5ffe7f6d3e10441927515))
* **bridges:** preserve transport images across app version stamps ([6180413](https://github.com/mikeng-io/nora/commit/6180413face4e34f4f2566adee503c148356a018))
* **bridges:** resolve the host collector from every transport ([2910bdd](https://github.com/mikeng-io/nora/commit/2910bdd8cd00b6e7295adedcebb88552cc3596e1))
* **bridges:** retain failed participation turns without replay ([1084b87](https://github.com/mikeng-io/nora/commit/1084b8707af7fbe3165384eb4e94aa6e2ca74ee6))
* **ci:** isolate reaction and lease timing contracts ([7fffa40](https://github.com/mikeng-io/nora/commit/7fffa409c5a3c5e25f26f9cb7a324352d34c7f9b))
* **ci:** run wall-clock latency guards without pytest worker contention ([ca08b35](https://github.com/mikeng-io/nora/commit/ca08b353e82bf929f8ba11860ddf2a51b6b1c298))

## [7.12.3](https://github.com/mikeng-io/nora/compare/v7.12.2...v7.12.3) (2026-10-31)


### Bug Fixes

* **spike:** preserve population strength in AGE and session-quality summaries ([986a9a3](https://github.com/mikeng-io/nora/commit/986a9a37def786ccdd12c6baf6a7d3b429f19b42))

## [7.12.2](https://github.com/mikeng-io/nora/compare/v7.12.1...v7.12.2) (2026-10-31)


### Maintenance

* **platforms:** specify observation occasion and tool exposure ([f2cb446](https://github.com/mikeng-io/nora/commit/f2cb446a208050bda485de43f30155af7cae063b))

## [7.12.1](https://github.com/mikeng-io/nora/compare/v7.12.0...v7.12.1) (2026-10-31)


### Bug Fixes

* **spike:** route judges through the host-reaching endpoint and AGE at the source ([cb7a248](https://github.com/mikeng-io/nora/commit/cb7a24812b0de9f57a1a7d2d2db2f0bb9023ef25))

## [7.12.0](https://github.com/mikeng-io/nora/compare/v7.11.57...v7.12.0) (2026-10-30)


### Features

* **obs:** route every root to SigNoz with model, identity and log correlation ([775b853](https://github.com/mikeng-io/nora/commit/775b8533a71296742e846f3fde6bd3794e4e832f))
* **signoz:** integrated self-hosted SigNoz observability (ADR 0034, #440) ([8c011bb](https://github.com/mikeng-io/nora/commit/8c011bb6aa6eca4e2608eaa1753871ed89204bae))
* **signoz:** repo-owned stack declaration, ingester config and alert provisioning ([40d5f50](https://github.com/mikeng-io/nora/commit/40d5f50f4783faaa77f37cd60a7c935c31832f72))


### Bug Fixes

* **ci:** install Sentry SDK in the development environment ([3482983](https://github.com/mikeng-io/nora/commit/348298339bf865035c41fddb8f6a416fc5d00ba0))
* **observability:** close five verified SigNoz review blockers ([631c03e](https://github.com/mikeng-io/nora/commit/631c03ef9703f91e1402e8f589943a027bd6eba0))
* **observability:** isolate HTTP instrumentation across app lifecycles ([20950ae](https://github.com/mikeng-io/nora/commit/20950ae3eed1515c3b1455d1cb6d513f4a87ddd3))
* **observability:** preserve correlation and retirement acceptance checks ([b2cc14b](https://github.com/mikeng-io/nora/commit/b2cc14b30570a837c9b9a006b85006ed7202be34))
* **observability:** require private SigNoz database passwords ([6b52974](https://github.com/mikeng-io/nora/commit/6b5297419e2d43b33d22e8fc284b27e82ed17cc7))
* **observability:** retain the cutover overlay across automated releases ([ecc85f2](https://github.com/mikeng-io/nora/commit/ecc85f29b30ccbaeac5b1ecfe523ef5998f972df))
* **release:** accept retired alert bridge only in previous manifests ([84882c7](https://github.com/mikeng-io/nora/commit/84882c7d83731785527b19a55a1355e6d9cb3787))
* **signoz:** close deployment defects and prove the stack end-to-end ([dd1363d](https://github.com/mikeng-io/nora/commit/dd1363d88d9bf646589fb3866052d2dfb3b5aa01))

## [7.11.57](https://github.com/mikeng-io/nora/compare/v7.11.56...v7.11.57) (2026-10-30)


### Bug Fixes

* **memory:** inject graph context before automatic decisions ([6bec06d](https://github.com/mikeng-io/nora/commit/6bec06d5addd17d34aca3e8cd4f4053d05923964))
* **memory:** preserve agenda scope and overlap safe graph prefetch ([5c32748](https://github.com/mikeng-io/nora/commit/5c327485d630787a11f3566ef4058b1edc2beb47))

## [7.11.56](https://github.com/mikeng-io/nora/compare/v7.11.55...v7.11.56) (2026-10-30)


### Bug Fixes

* **spike:** quote AGE cypher arguments so sa.text can execute them ([9dcae2e](https://github.com/mikeng-io/nora/commit/9dcae2e78b2d58333c765521788969ffc2c5653f))

## [7.11.55](https://github.com/mikeng-io/nora/compare/v7.11.54...v7.11.55) (2026-10-30)


### Bug Fixes

* **evals:** resolve the default source URL from the deployment's credential source ([9eb45b1](https://github.com/mikeng-io/nora/commit/9eb45b1542cb3d665f782aa0fb2025bf888e2b73))
* **scripts:** exit nonzero when character synthesis draws error or go unstable ([8e66726](https://github.com/mikeng-io/nora/commit/8e667265c42ca88ca1e1b6a1d5f798169e4fa0e8))
* **skills:** include every declared location-routing negative ([495f35d](https://github.com/mikeng-io/nora/commit/495f35da68a7a9cc8473aa082c384ab7a31c99c6))
* **skills:** stop failed trace reads and clarify builder routing ([afa6213](https://github.com/mikeng-io/nora/commit/afa62138e29530d997642125b50fa1cd3d03ef53))
* **spike:** score the nested Relation inside each connected GraphEdge ([c9c192d](https://github.com/mikeng-io/nora/commit/c9c192da08aa8546f304f86f8361ede8ac559e94))

## [7.11.54](https://github.com/mikeng-io/nora/compare/v7.11.53...v7.11.54) (2026-10-30)


### Bug Fixes

* **evals:** check the replay subjects effective embedder configuration ([8fb273b](https://github.com/mikeng-io/nora/commit/8fb273bd6d0f63c4da980ae38bac37faced02580))
* **scripts:** the memory-graph spike indexes each replay sandbox before inspect ([064d1a0](https://github.com/mikeng-io/nora/commit/064d1a0448f520ead952e888d843e45a176cdede))

## [7.11.53](https://github.com/mikeng-io/nora/compare/v7.11.52...v7.11.53) (2026-10-30)


### Bug Fixes

* **replay:** restore recorded session clocks and typed subject overrides ([e7dcd15](https://github.com/mikeng-io/nora/commit/e7dcd157b03d3150cbca337f7ce03b91b97244c9))

## [7.11.52](https://github.com/mikeng-io/nora/compare/v7.11.51...v7.11.52) (2026-10-30)


### Maintenance

* **memory:** bound Honcho cutover acceptance to available evidence ([242e295](https://github.com/mikeng-io/nora/commit/242e29598fc1e30ef7f0ecf58c8cad97b4473670))
* **memory:** qualify remaining historical cutover formulas ([8d32ab7](https://github.com/mikeng-io/nora/commit/8d32ab7ac2a41338b07d8ae562bc94025c31623e))

## [7.11.51](https://github.com/mikeng-io/nora/compare/v7.11.50...v7.11.51) (2026-10-30)


### Maintenance

* **observability:** align dependent design bundles with SigNoz ([590e5b1](https://github.com/mikeng-io/nora/commit/590e5b1fd7e806e62b262a8daf21aa1eab6bad72))
* **observability:** record the SigNoz migration design ([396c7a6](https://github.com/mikeng-io/nora/commit/396c7a68ed317fca400946de5e1373f0e28c5cd9))

## [7.11.50](https://github.com/mikeng-io/nora/compare/v7.11.49...v7.11.50) (2026-10-30)


### Features

* **memory:** measure recorded Cognition sessions in the snapshot spike ([f1648d8](https://github.com/mikeng-io/nora/commit/f1648d80ad5adc6c0561e585536f7783bd4d3073))


### Bug Fixes

* **memory:** close snapshot spike review measurement gaps ([2c4f5cb](https://github.com/mikeng-io/nora/commit/2c4f5cb33e1abf9a0bfd099f381a7c9355d24135))

## [7.11.49](https://github.com/mikeng-io/nora/compare/v7.11.48...v7.11.49) (2026-10-30)


### Maintenance

* **memory:** preserve graph findings and platform observation design ([c156fea](https://github.com/mikeng-io/nora/commit/c156feada35e8f74aacf227234fbe30cbed7f230))
* **memory:** reference audited source by verified symbols ([9dddd00](https://github.com/mikeng-io/nora/commit/9dddd0039967e92f7bb4ca395a5d695f107722ec))
* **platforms:** expand observation contracts into a design bundle ([33748b6](https://github.com/mikeng-io/nora/commit/33748b64458df4928e144068696bcfae6274db8f))
* **platforms:** give observation acceptance one owner ([a2b8c22](https://github.com/mikeng-io/nora/commit/a2b8c22f46bf17804f49c6ab6ebce494f30f0489))

## [7.11.48](https://github.com/mikeng-io/nora/compare/v7.11.47...v7.11.48) (2026-10-30)


### Bug Fixes

* **cognition:** keep reading unclaimed ids written as a string or null ([c92816a](https://github.com/mikeng-io/nora/commit/c92816ac37ce3346cdbd420c30b993c4ac33a6ee))
* **cognition:** read a recorded session agenda written as a string ([c76c264](https://github.com/mikeng-io/nora/commit/c76c2646d0f3ea8a3860a57121f3363c429aa22b))
* **cognition:** replay a wake whose detail was stored as a string ([64eba21](https://github.com/mikeng-io/nora/commit/64eba21842c747f8f7367a329bb3a429489aa8b6))

## [7.11.47](https://github.com/mikeng-io/nora/compare/v7.11.46...v7.11.47) (2026-10-30)


### Features

* **evals:** anchor cognition scenarios on recorded wakes ([fe4c7c7](https://github.com/mikeng-io/nora/commit/fe4c7c7507436fec49d1fd14d7946af1fd711b22))
* **evals:** anchor scenarios on recorded wakes, in progress ([5efb8d8](https://github.com/mikeng-io/nora/commit/5efb8d89b2f771fa6d730565dc1b9c99731c20f2))


### Bug Fixes

* **evals:** an inspection returns the render before any session row is written ([7504b9e](https://github.com/mikeng-io/nora/commit/7504b9eeebc6cb66e8a708a17f8f8e0ce66cbd09))
* **evals:** the anchor confirmation's prompt is a declared context-assembly occasion ([5f77b91](https://github.com/mikeng-io/nora/commit/5f77b911c7646e879b202d75148b4c8f71e53984))
* **evals:** the confirmation's memory read reduces profile lines to chain heads first ([06afdb0](https://github.com/mikeng-io/nora/commit/06afdb0cfba23aab8d07bdfb4c5ac7e1be624aac))
* **evals:** the context selector's prompt is a declared context-assembly occasion ([bfbdf03](https://github.com/mikeng-io/nora/commit/bfbdf030355c12a2cb7ff990d4bd2397ed5d5208))

## [7.11.46](https://github.com/mikeng-io/nora/compare/v7.11.45...v7.11.46) (2026-10-30)


### Maintenance

* **bridges:** clarify receive preflight and reader election scope ([b0ea7ff](https://github.com/mikeng-io/nora/commit/b0ea7fff57a7e0da962386e9ecf240ccb2acbe7f))
* **bridges:** resolve ingress and recovery review gaps ([3740cb8](https://github.com/mikeng-io/nora/commit/3740cb85624fac81795c4a03f0a55c730d195050))
* **bridges:** specify durable platform handoff across app releases ([c8824d8](https://github.com/mikeng-io/nora/commit/c8824d8c48e67ae467677d820340660d22e5bff8))

## [7.11.45](https://github.com/mikeng-io/nora/compare/v7.11.44...v7.11.45) (2026-10-30)


### Maintenance

* **memory:** use one vocabulary for registered notebook tools ([2da875d](https://github.com/mikeng-io/nora/commit/2da875d1bfed16403682fd0988ec91cee2986856))
* restore the note retirements metric name ([7855ed3](https://github.com/mikeng-io/nora/commit/7855ed317f8d288d38aa8bce0a02ddf563109b48))

## [7.11.44](https://github.com/mikeng-io/nora/compare/v7.11.43...v7.11.44) (2026-10-30)


### Bug Fixes

* **cognition:** close the review's gaps in the one session ([27b1bef](https://github.com/mikeng-io/nora/commit/27b1bef6387e11dbde96b32069ffdd4e2937e8f4))
* **cognition:** include message-owned evidence in wake comprehension ([377d51d](https://github.com/mikeng-io/nora/commit/377d51d134ad459ebaebee7e32f3fd912f9ff456))
* **cognition:** preserve the disabled surface and expose operator requeue ([8d2fb29](https://github.com/mikeng-io/nora/commit/8d2fb29808e9a28cdb0b9571a53b63b52cc77a13))
* **cognition:** replay social batches and relink committed Register rows ([27396cb](https://github.com/mikeng-io/nora/commit/27396cb201f41bfb2bc54922592867641b143134))
* **cognition:** respect the eval boundary and return local admission refusals ([660119f](https://github.com/mikeng-io/nora/commit/660119fc0cec3f3d535d3279dbfe8d3e8bed8fdf))
* **cognition:** run a wake whose message is not projected yet ([a22b628](https://github.com/mikeng-io/nora/commit/a22b6287c3b40126702130fcf3d02e5b3df81b23))

## [7.11.43](https://github.com/mikeng-io/nora/compare/v7.11.42...v7.11.43) (2026-10-30)


### Bug Fixes

* **evals:** dial named model providers on loopback from the host ([7f142af](https://github.com/mikeng-io/nora/commit/7f142afb0861dfc1d31d0615b197b6fe8536da96))
* **evals:** give the judge's endpoint the same host rewrite ([1be6393](https://github.com/mikeng-io/nora/commit/1be63932ccc0ed068e684e88b9ea212ffe086b73))

## [7.11.42](https://github.com/mikeng-io/nora/compare/v7.11.41...v7.11.42) (2026-10-30)


### Features

* **memory:** return scoped subgraphs from memory search and read ([d2c58e6](https://github.com/mikeng-io/nora/commit/d2c58e647f1236f5d88489a26253845cb1ff2438))


### Bug Fixes

* **memory:** declare memory_search's person statuses and note the narrowing gap ([87afd17](https://github.com/mikeng-io/nora/commit/87afd173cdc48301c4ec167d3977181ee88be258))
* **memory:** let a narrowed memory_search walk again in the same turn ([b93e1b1](https://github.com/mikeng-io/nora/commit/b93e1b1c9ee9029a38fc86ecc51eca06ad55e9af))
* **tools:** list memory_search's statuses as before ([dca8dd7](https://github.com/mikeng-io/nora/commit/dca8dd7e616731ce0dbd0166926a2d6dc9ec14bb))
* **tools:** restore memory_search's argument guidance ([17d5e20](https://github.com/mikeng-io/nora/commit/17d5e20dba599fc78e35e7c370df66370a7a70b4))

## [7.11.41](https://github.com/mikeng-io/nora/compare/v7.11.40...v7.11.41) (2026-10-30)


### Bug Fixes

* **ops:** keep host commands usable after secret migration ([f3c8eb2](https://github.com/mikeng-io/nora/commit/f3c8eb2b969ad97285950fc3fe2daaafce0e65be))

## [7.11.40](https://github.com/mikeng-io/nora/compare/v7.11.39...v7.11.40) (2026-10-30)


### Bug Fixes

* **config:** resolve secrets for host Compose audit sync ([c80dcdd](https://github.com/mikeng-io/nora/commit/c80dcdd046a2e3476a681dfbc4e017a715842a30))

## [7.11.39](https://github.com/mikeng-io/nora/compare/v7.11.38...v7.11.39) (2026-10-30)


### Bug Fixes

* **deploy:** write secret projections in the writable control directory ([1eb32c6](https://github.com/mikeng-io/nora/commit/1eb32c6e695398bd13da738c3dca78faaa2e49a0))
* **secrets:** exclude generated delivery files at every depth ([1415cc9](https://github.com/mikeng-io/nora/commit/1415cc9683a80e08687ba5a140b7bb4b662e2167))

## [7.11.38](https://github.com/mikeng-io/nora/compare/v7.11.37...v7.11.38) (2026-10-30)


### Bug Fixes

* **config:** complete judge routing and degrade missing media credentials ([3d26c18](https://github.com/mikeng-io/nora/commit/3d26c1842d73ecdd900a793ad7a17ae64ffe7cb0))
* **config:** limit missing-credential warnings to provider names ([30c2a52](https://github.com/mikeng-io/nora/commit/30c2a52ee290b2ba0cd0e174274c20d074912d66))

## [7.11.37](https://github.com/mikeng-io/nora/compare/v7.11.36...v7.11.37) (2026-10-29)


### Bug Fixes

* **evals:** cover Cantonese anchor forms and carry each rule's strength ([f25a082](https://github.com/mikeng-io/nora/commit/f25a082e75f9fd6c65122031a00f4228ac70089b))
* **evals:** select plausible cognition anchor candidates ([a65636d](https://github.com/mikeng-io/nora/commit/a65636de5c5e6e92b6f464249a6000f027db8470))

## [7.11.36](https://github.com/mikeng-io/nora/compare/v7.11.35...v7.11.36) (2026-10-29)


### Bug Fixes

* **evals:** name the confirmer's answer form instead of a response format ([377206c](https://github.com/mikeng-io/nora/commit/377206ce709cbcc48bf937ece1e894fad9b4b39c))

## [7.11.35](https://github.com/mikeng-io/nora/compare/v7.11.34...v7.11.35) (2026-10-29)


### Features

* **evals:** confirm cognition anchors with the deployment model ([f294210](https://github.com/mikeng-io/nora/commit/f294210a42ca9c33f5e167e743205ffacb75d71d))


### Bug Fixes

* **evals:** bound the confirmer's window and pin its scenario table ([3d133be](https://github.com/mikeng-io/nora/commit/3d133bef7c38f1a9a4d834e9259145a880221e1c))

## [7.11.34](https://github.com/mikeng-io/nora/compare/v7.11.33...v7.11.34) (2026-10-29)


### Bug Fixes

* **issues:** recognize the documented Note tier area ([2920fd1](https://github.com/mikeng-io/nora/commit/2920fd1312e276d7d93bf4b8e1866643005f817c))

## [7.11.33](https://github.com/mikeng-io/nora/compare/v7.11.32...v7.11.33) (2026-10-29)


### Maintenance

* **portal:** await download persistence before cleanup ([452fccf](https://github.com/mikeng-io/nora/commit/452fccf6e76d4e2dd25bdbc31889e719ccc37270))
* bind security findings to the analyzed merge and isolate baseline runs ([784944e](https://github.com/mikeng-io/nora/commit/784944e142c56ec1d7735f0a89f23641edcc84f2))
* resolve query-pack rules in CodeQL SARIF ([33aa092](https://github.com/mikeng-io/nora/commit/33aa0922a2de39f7dd4d1e46f35b5a81a8c620c0))
* select PR checks by changed inputs and consolidate workflows ([5e169a1](https://github.com/mikeng-io/nora/commit/5e169a16b07db4587dbbb663603c7cdbd4bfd0b8))

## [7.11.32](https://github.com/mikeng-io/nora/compare/v7.11.31...v7.11.32) (2026-10-29)


### Maintenance

* **cognition:** add the parked one-session scenario suite ([ce23f74](https://github.com/mikeng-io/nora/commit/ce23f749f11836e008bc9f4c8908a3424e46aafb))
* **cognition:** bind non-empty readings and widen the withheld acts ([595a6f7](https://github.com/mikeng-io/nora/commit/595a6f7554e4da78cad89eda017226e0f232a610))

## [7.11.31](https://github.com/mikeng-io/nora/compare/v7.11.30...v7.11.31) (2026-10-29)


### Maintenance

* **issues:** mark incomplete reports and clear feedback on correction ([a0850e0](https://github.com/mikeng-io/nora/commit/a0850e05b1c0c1735c2d30231ee739ee7c948d1c))

## [7.11.30](https://github.com/mikeng-io/nora/compare/v7.11.29...v7.11.30) (2026-10-29)


### Maintenance

* **cognition:** brief the one-session build, scenarios first ([cb4b99b](https://github.com/mikeng-io/nora/commit/cb4b99b5ed7bf4ffb37aa60ca7806fd1bace037c))
* **cognition:** move the harness with the runner, require consumption tests ([762d3cd](https://github.com/mikeng-io/nora/commit/762d3cd07d4f30501645e77c3c3867cc84d8d69c))

## [7.11.29](https://github.com/mikeng-io/nora/compare/v7.11.28...v7.11.29) (2026-10-29)


### Security

* **deps:** bump the npm-security group across 4 directories with 3 updates ([b03c4ae](https://github.com/mikeng-io/nora/commit/b03c4ae4232b42a69cb11a38889d3f44956b483c))

## [7.11.28](https://github.com/mikeng-io/nora/compare/v7.11.27...v7.11.28) (2026-10-29)


### Maintenance

* **cognition:** correct the work-item coverage and carry retries to the wake ([a229097](https://github.com/mikeng-io/nora/commit/a229097a1e8a445878287eff7f689090b5d8efd1))
* **cognition:** one session comprehends, connects and decides ([c2315c2](https://github.com/mikeng-io/nora/commit/c2315c2587a8d7958c2eaa8e6abac66565c2eccd))

## [7.11.27](https://github.com/mikeng-io/nora/compare/v7.11.26...v7.11.27) (2026-10-29)


### Bug Fixes

* **memory:** resolve step one's person ends and refuse untargeted evidence ([9be5d26](https://github.com/mikeng-io/nora/commit/9be5d26f40df9eed2268fcc78d548fa080d8681b))
* **spike:** mark productive writes, each smoke mark on its own ([aa936d8](https://github.com/mikeng-io/nora/commit/aa936d8ac70b0cda4bd34af591b1f7bb7a5cea81))

## [7.11.26](https://github.com/mikeng-io/nora/compare/v7.11.25...v7.11.26) (2026-10-29)


### Bug Fixes

* **memory:** echo only schema field names and error types on a refusal ([f59f691](https://github.com/mikeng-io/nora/commit/f59f6917bb5548c79e15b3a373c3e1f3f92f72c1))
* **memory:** tell step one where its write was the wrong shape ([50ce3f2](https://github.com/mikeng-io/nora/commit/50ce3f2d7bab6de5fb02aab11b9de42bae810d53))

## [7.11.25](https://github.com/mikeng-io/nora/compare/v7.11.24...v7.11.25) (2026-10-29)


### Features

* **cognition:** measure topic activity and stage shadow accounts ([88c1cbf](https://github.com/mikeng-io/nora/commit/88c1cbf3bc7984e4517439eba93a6e4c450fd9d8))
* **notebook:** add shared entry revisions with topic rules ([ebe17c9](https://github.com/mikeng-io/nora/commit/ebe17c9ae350b69217920ff4e9b24330ef9448bd))

## [7.11.24](https://github.com/mikeng-io/nora/compare/v7.11.23...v7.11.24) (2026-10-29)


### Maintenance

* **memory:** correct the PROV mapping on entity, polarity and time ([2164741](https://github.com/mikeng-io/nora/commit/216474151f63c626c304b0999fe9973b5ddf8296))
* **memory:** reference the graph's provenance to W3C PROV ([59c1ca6](https://github.com/mikeng-io/nora/commit/59c1ca603088e6d56ab635d56ac5f34acf5d49d4))

## [7.11.23](https://github.com/mikeng-io/nora/compare/v7.11.22...v7.11.23) (2026-10-29)


### Bug Fixes

* **memory:** offer step one the about relation from what it read ([3e02f32](https://github.com/mikeng-io/nora/commit/3e02f326172ed03a217fe19f204c7547f1b13cfb))
* **memory:** show step one the graph vocabulary, and add topics ([d26d690](https://github.com/mikeng-io/nora/commit/d26d690836ab18bfaa7ba52008b6c9870676e84b))

## [7.11.22](https://github.com/mikeng-io/nora/compare/v7.11.21...v7.11.22) (2026-10-29)


### Maintenance

* **notebook:** amend turn records for the decision split ([94811be](https://github.com/mikeng-io/nora/commit/94811bebc1173ecb4bd65d557b47872ccceaf3be))
* **notebook:** organise the Notebook by memory type, not tiers ([3fcd9ee](https://github.com/mikeng-io/nora/commit/3fcd9ee8180c49993abea675a3f8f913246715de))
* **notebook:** record how the memory types relate to the profile ([f8b9ebd](https://github.com/mikeng-io/nora/commit/f8b9ebddd1d604ef8410e25c3a492e6f01f55291))

## [7.11.21](https://github.com/mikeng-io/nora/compare/v7.11.20...v7.11.21) (2026-10-29)


### Bug Fixes

* **memory:** put items with a media source in the spike's attachment stratum ([4457126](https://github.com/mikeng-io/nora/commit/44571262a9eb25e9f10627512e84587a90337c28))
* **memory:** score spike readings from the item's tuple-shaped sources ([b9cf618](https://github.com/mikeng-io/nora/commit/b9cf6181d8e0c33c57dba8168022e311e9cd6250))

## [7.11.20](https://github.com/mikeng-io/nora/compare/v7.11.19...v7.11.20) (2026-10-29)


### Bug Fixes

* **memory:** build the spike's search backend the way production does ([3dd12d5](https://github.com/mikeng-io/nora/commit/3dd12d5cf53422d1e02917457b21474c7cc91f81))

## [7.11.19](https://github.com/mikeng-io/nora/compare/v7.11.18...v7.11.19) (2026-10-29)


### Bug Fixes

* **memory:** count render budgets without the dev-only tiktoken ([83fb83e](https://github.com/mikeng-io/nora/commit/83fb83e8abead652ecf355e2f28c14f07f73e4c1))
* **test:** judge only runtime imports with a local provider ([5478426](https://github.com/mikeng-io/nora/commit/5478426c17a04add01afffa488711a83fba76950))

## [7.11.18](https://github.com/mikeng-io/nora/compare/v7.11.17...v7.11.18) (2026-10-29)


### Features

* **memory:** add an operator snapshot graph spike ([ed80a47](https://github.com/mikeng-io/nora/commit/ed80a47bf633f4ec91c59c7d44ca8a88bc737175))


### Bug Fixes

* **memory:** count spike sessions per work item and report token cost ([d86907d](https://github.com/mikeng-io/nora/commit/d86907d7d2d6b4fcd5d4092bf17fbd59acf48278))
* **memory:** refuse snapshot database routing overrides ([4d8374a](https://github.com/mikeng-io/nora/commit/4d8374a6f088a7c1ee8bce83af7bc091b6fba27d))

## [7.11.17](https://github.com/mikeng-io/nora/compare/v7.11.16...v7.11.17) (2026-10-29)


### Bug Fixes

* **domain:** a set minus a LiveSet yields a working set, not a spent generator ([00bfc3a](https://github.com/mikeng-io/nora/commit/00bfc3abd7c3be281c5b65baf55823f0a7a61adc))
* **domain:** type _from_iterable over its own TypeVar per the AbstractSet contract ([bbe6e2f](https://github.com/mikeng-io/nora/commit/bbe6e2f0f669ba51ada113a76fd5a1908b4981ff))

## [7.11.16](https://github.com/mikeng-io/nora/compare/v7.11.15...v7.11.16) (2026-10-28)


### Features

* **discord:** admit a whole server by guild id, with threads as tags in their channel's room ([87ce614](https://github.com/mikeng-io/nora/commit/87ce6142d19e4b6da93a0bba40d2ad33c374d3c1))


### Bug Fixes

* **discord:** enumerate rooms() in every room consumer, fail the absorb read closed on a mid-turn vanish ([50b9cf6](https://github.com/mikeng-io/nora/commit/50b9cf6de6e75e2539e492d9868f1d375ec853e6))

## [7.11.15](https://github.com/mikeng-io/nora/compare/v7.11.14...v7.11.15) (2026-10-28)


### Features

* **memory:** comprehend graph arrivals and reshape profiles in shadow ([903bee2](https://github.com/mikeng-io/nora/commit/903bee2424c48a2404c38b5c33e5a8bfaf576b55))


### Bug Fixes

* **memory:** consume graph arrivals and retry Register link projections ([7c553a0](https://github.com/mikeng-io/nora/commit/7c553a05a76e743598165930cef1511b57995354))
* **memory:** reopen Register links and isolate shadow proposal refusals ([6123e4e](https://github.com/mikeng-io/nora/commit/6123e4eed24aaf8210685fdb648b7f5bc446807f))

## [7.11.14](https://github.com/mikeng-io/nora/compare/v7.11.13...v7.11.14) (2026-10-28)


### Maintenance

* **tooling:** connect project agents to Blender MCP ([261bc0f](https://github.com/mikeng-io/nora/commit/261bc0fe9f0042bb5adb6ba9b4ebebbca27f708b))

## [7.11.13](https://github.com/mikeng-io/nora/compare/v7.11.12...v7.11.13) (2026-10-28)


### Features

* **memory:** persist the scoped graph and queue cognition inputs ([1ba8d3e](https://github.com/mikeng-io/nora/commit/1ba8d3e25ffec0833fe353f65e2b47273bd6c1fe))


### Bug Fixes

* **memory:** follow live identity and room policy in graph projection ([c172209](https://github.com/mikeng-io/nora/commit/c17220947bce802c839c613f18c0dfdcd6d7edc4))
* **memory:** preserve graph projection exclusions and prove hub bounds ([b6c122b](https://github.com/mikeng-io/nora/commit/b6c122ba5f0ea939a0064862c5680ece632da3f4))

## [7.11.12](https://github.com/mikeng-io/nora/compare/v7.11.11...v7.11.12) (2026-10-28)


### Features

* **policy:** hot-reload validated identity and room policy ([61459ac](https://github.com/mikeng-io/nora/commit/61459aca908103620dbbe32571b7b479efc2fcc1))


### Bug Fixes

* **culture:** resolve room policy lookups live, not at boot ([d3040ee](https://github.com/mikeng-io/nora/commit/d3040ee75eca3bcafaec3145a1c763ae6c811d66))
* **policy:** retain declared workspace routes when the last room leaves ([d360cfb](https://github.com/mikeng-io/nora/commit/d360cfb32697f53e17b6f98fc62e4ef00ad2a638))

## [7.11.11](https://github.com/mikeng-io/nora/compare/v7.11.10...v7.11.11) (2026-10-28)


### Maintenance

* **memory:** let curation read the private scope and keep ledger links in the notebook layer ([4b6078c](https://github.com/mikeng-io/nora/commit/4b6078c79f9f9b8d4f07276df64e67d37ef847bf))
* **memory:** settle where the graph meets the DM, ledger and personalisation bundles ([2d2958b](https://github.com/mikeng-io/nora/commit/2d2958be81a179893647da194d00867e2c821e20))

## [7.11.10](https://github.com/mikeng-io/nora/compare/v7.11.9...v7.11.10) (2026-10-28)


### Maintenance

* **mcp:** add project Sentry OAuth connection ([32c4323](https://github.com/mikeng-io/nora/commit/32c4323db0391301d2fcd8b1f5ddfe09ec38655a))
* Merge branch 'master' into config/sentry-project-mcp ([3fd0172](https://github.com/mikeng-io/nora/commit/3fd0172c55fa5334c7b82b5387a9876bddb0263d))
* Merge pull request #332 from mikeng-io/config/sentry-project-mcp ([e60d2a6](https://github.com/mikeng-io/nora/commit/e60d2a6222f43c7badb3f86970a363cef8deb869))

## [7.11.9](https://github.com/mikeng-io/nora/compare/v7.11.8...v7.11.9) (2026-10-28)


### Bug Fixes

* **memory:** key identity pointers per unit and fix an entity's unit ([069b986](https://github.com/mikeng-io/nora/commit/069b986fff693247233f3e049a57f6a73c497fcf))
* **memory:** make pointer ids unique across kinds and pin cross-unit same_as ([8b85661](https://github.com/mikeng-io/nora/commit/8b856617e2bf8ab204623d99b1c1991753dd938d))

## [7.11.8](https://github.com/mikeng-io/nora/compare/v7.11.7...v7.11.8) (2026-10-28)


### Features

* **memory:** define the shared graph storage and admission contract ([c962d5c](https://github.com/mikeng-io/nora/commit/c962d5c95d695ca9a8707947f44692d2337eab95))


### Bug Fixes

* **memory:** add relation corrections and entity lookup to the graph contract ([1695dd1](https://github.com/mikeng-io/nora/commit/1695dd1466fe1d8616804020fe0e2ecdaa59196c))
* **memory:** require asserted_at, accumulate attributes, name the batch arguments ([61a6434](https://github.com/mikeng-io/nora/commit/61a64348bfeead0766df568ea20e3992bd57c737))

## [7.11.7](https://github.com/mikeng-io/nora/compare/v7.11.6...v7.11.7) (2026-10-28)


### Maintenance

* **cognition:** describe the one loop in the cognition bundle itself ([f9550ea](https://github.com/mikeng-io/nora/commit/f9550ea52a24b2c5a33b8d0af6845fd818f1620b))
* **cognition:** fix the frontmatter and point every old-topology section at the one loop ([e027329](https://github.com/mikeng-io/nora/commit/e0273299a3533595d05ec73018f3b943744740b3))

## [7.11.6](https://github.com/mikeng-io/nora/compare/v7.11.5...v7.11.6) (2026-10-28)


### Maintenance

* **memory:** push the graph preview into comprehension ([8de3ec5](https://github.com/mikeng-io/nora/commit/8de3ec598608fe6bb8c1d3eadf9ecc43e1ac8675))

## [7.11.5](https://github.com/mikeng-io/nora/compare/v7.11.4...v7.11.5) (2026-10-28)


### Maintenance

* **memory:** comprehend on arrival and fold culture and lessons into Cognition ([54aecaf](https://github.com/mikeng-io/nora/commit/54aecaf7a57de00e75711e73851cd6a6fb9377b3))
* **memory:** correct the culture readers and wake reasons in node 27 ([518b412](https://github.com/mikeng-io/nora/commit/518b412e9bcf56894110826b379d4516da292583))

## [7.11.4](https://github.com/mikeng-io/nora/compare/v7.11.3...v7.11.4) (2026-10-28)


### Maintenance

* **memory:** apply review fixes to the memory graph node ([3d13a0f](https://github.com/mikeng-io/nora/commit/3d13a0fe4191711c4a0f2f837d5b1d6b3562305c))
* **memory:** make Cognition the one loop that comprehends, reshapes and acts ([e98298c](https://github.com/mikeng-io/nora/commit/e98298c543349dc0fedda83af9010adf0099ab90))
* **memory:** make the memory a graph with a research loop ([e67e9d5](https://github.com/mikeng-io/nora/commit/e67e9d5db4bc5bfa5b112b7eac4f3083f85777bf))
* **memory:** place the memory loop before Cognition and give each item one writer ([92b517b](https://github.com/mikeng-io/nora/commit/92b517bc9afc0a9f5a26072db2b5a88bf80276d8))
* **memory:** ratify the memory graph and name who writes each relation ([5cdf6c1](https://github.com/mikeng-io/nora/commit/5cdf6c19f96877fd07bd1c4175fb7807299f4452))
* **memory:** ship step 2 before the backfill and measure its cost ([c998b86](https://github.com/mikeng-io/nora/commit/c998b86a126a04569c536d817f1a2629e53b529d))

## [7.11.3](https://github.com/mikeng-io/nora/compare/v7.11.2...v7.11.3) (2026-10-28)


### Bug Fixes

* **profile:** keep register relevance reads selective ([2ae6032](https://github.com/mikeng-io/nora/commit/2ae603257dae3ed0d7943e21e0969958fd36926c))
* **profile:** reuse scoped projections in source checks ([8d99c5c](https://github.com/mikeng-io/nora/commit/8d99c5cb022a3b2ad1cc26e8d3208bfd814d22ad))

## [7.11.2](https://github.com/mikeng-io/nora/compare/v7.11.1...v7.11.2) (2026-10-28)


### Bug Fixes

* **deploy:** preserve unchanged release artifacts and containers ([71b0a59](https://github.com/mikeng-io/nora/commit/71b0a5949f713257a8201162a4338802f196a135))
* **deploy:** verify retained containers against their restart baseline ([f0bd019](https://github.com/mikeng-io/nora/commit/f0bd01961c75f6eb7b19aa53d18ae0f9c63145d7))

## [7.11.1](https://github.com/mikeng-io/nora/compare/v7.11.0...v7.11.1) (2026-10-28)


### Bug Fixes

* **record:** align extraction schema checks with drop counts ([08eb580](https://github.com/mikeng-io/nora/commit/08eb580cfaf57250b97aa2062a6d34427dc58bbd))
* **record:** publish valid extraction claims and record provenance drops ([5e5cb5c](https://github.com/mikeng-io/nora/commit/5e5cb5c12de49c2884b7958090d12b9ddc2b0516))
* **release:** describe internal-only releases in their notes ([9a1c646](https://github.com/mikeng-io/nora/commit/9a1c64686fd7056b06695b619b7a6bf22abd696a))


### Changes

* **policy:** a unit may hold two rooms on one platform ([02a0148](https://github.com/mikeng-io/nora/commit/02a014801e7a28e96532e9d50ebe00b15fec9587))

## [7.11.0](https://github.com/mikeng-io/nora/compare/v7.10.0...v7.11.0) (2026-10-27)


### Features

* **record:** backfill historical extraction without delaying live messages ([e3c54f2](https://github.com/mikeng-io/nora/commit/e3c54f2af10e800f9327ec3731347b7e5127c704))


### Bug Fixes

* **record:** retain historical Nora context and commit backfill in chunks ([2662a5d](https://github.com/mikeng-io/nora/commit/2662a5d1a05acc6d39e701b29817f1604488b3d1))

## [7.10.0](https://github.com/mikeng-io/nora/compare/v7.9.0...v7.10.0) (2026-10-27)


### Features

* **app:** archive the downloads library as one zip ([a16f734](https://github.com/mikeng-io/nora/commit/a16f734cdcafb851434dcddb29deaf4dff874bce))


### Bug Fixes

* **app:** name downloads after the media, not download.<ext> ([9a78514](https://github.com/mikeng-io/nora/commit/9a78514375e13bacc8d3adc1d93a972134c1159f))

## [7.9.0](https://github.com/mikeng-io/nora/compare/v7.8.1...v7.9.0) (2026-10-27)


### Features

* **portal:** a More sheet on the phone's bottom bar reaches every rail destination ([1b1c287](https://github.com/mikeng-io/nora/commit/1b1c2872a30b059ad0e778b30857a1c81f2d12ba))


### Bug Fixes

* **portal:** reserve the scrollbar gutter so scroll-lock no longer pops the page ([2086a1d](https://github.com/mikeng-io/nora/commit/2086a1df53e69b5082a9ae3f05cae012a97864c1))

## [7.8.1](https://github.com/mikeng-io/nora/compare/v7.8.0...v7.8.1) (2026-10-27)


### Bug Fixes

* **app:** name a converted download after its own file ([61d108a](https://github.com/mikeng-io/nora/commit/61d108a64937d01a78d6f5b43dfe19555b025f4a))

## [7.8.0](https://github.com/mikeng-io/nora/compare/v7.7.0...v7.8.0) (2026-10-27)


### Features

* **app:** let a downloaded video convert to an audio format ([34ef871](https://github.com/mikeng-io/nora/commit/34ef87180bb16f52b13902dbf1f620f6175bcf4b))

## [7.7.0](https://github.com/mikeng-io/nora/compare/v7.6.0...v7.7.0) (2026-10-27)


### Features

* **relay:** address send_to by room within the unit ([09bf838](https://github.com/mikeng-io/nora/commit/09bf838b2ec291848926e28bdbc25c5a15df9fc6))

## [7.6.0](https://github.com/mikeng-io/nora/compare/v7.5.0...v7.6.0) (2026-10-27)


### Features

* **record:** ground reply claims and bound extraction retries ([d39ce44](https://github.com/mikeng-io/nora/commit/d39ce4434409b51fc0b3702cb77dd70d6db3d508))


### Bug Fixes

* **record:** accept extraction spans verbatim or decoded ([4c42314](https://github.com/mikeng-io/nora/commit/4c4231432c701441446ab56c05737715a344e2d6))
* **record:** align extraction references and escaped source spans ([8df302c](https://github.com/mikeng-io/nora/commit/8df302ce03b5995a88b4d14f370ffa1b5e4e8722))

## [7.5.0](https://github.com/mikeng-io/nora/compare/v7.4.0...v7.5.0) (2026-10-27)


### Features

* **standing:** retain decisions and topic threads beside the paragraph ([ad4c86b](https://github.com/mikeng-io/nora/commit/ad4c86bae9425d1d2530fc8d9672892aff316c82))


### Bug Fixes

* **standing:** report uncheckable threads and preserve timestamp groups ([8e613d0](https://github.com/mikeng-io/nora/commit/8e613d0ee6f4f7b66444522d9052766de1ce3d9f))
* **standing:** retain ledger read provenance in turn records ([1061d4e](https://github.com/mikeng-io/nora/commit/1061d4e0c29d58647313276a16f98a23c32fb6d1))

## [7.4.0](https://github.com/mikeng-io/nora/compare/v7.3.1...v7.4.0) (2026-10-27)


### Features

* **app:** downloads conversion, thumbnails, and 24h retention ([20c7c85](https://github.com/mikeng-io/nora/commit/20c7c856e4ccc2d1519cb546d43cff06d4e8b9d5))


### Bug Fixes

* **app:** conversion round 3 — muxer-safe staging, job-dir thumbs, owned publish ([4d5d8c0](https://github.com/mikeng-io/nora/commit/4d5d8c05bc156165ec8f465d4a6c690d51a478bc))
* **app:** downloads round-2 review — thumb collisions, atomic convert, sweep ([7956a11](https://github.com/mikeng-io/nora/commit/7956a1117e2ae1cb692c1530f585fd9a45cad6d2))
* **app:** single-entry conversion finish, delete-safe publish ([ef45bc0](https://github.com/mikeng-io/nora/commit/ef45bc0a465f4f05a97b2a6d7a6110eda6d9699a))

## [7.3.1](https://github.com/mikeng-io/nora/compare/v7.3.0...v7.3.1) (2026-10-27)


### Security

* **portal:** show presence only to people who share a circle ([6d8ce7c](https://github.com/mikeng-io/nora/commit/6d8ce7c691f37fb3e10e8334edad67c67dc9d0a5))

## [7.3.0](https://github.com/mikeng-io/nora/compare/v7.2.0...v7.3.0) (2026-10-27)


### Features

* **app:** /downloads, a yt-dlp batch downloader for the circle ([6f06f73](https://github.com/mikeng-io/nora/commit/6f06f73e5514a25dd3ba753f17af38fc5737fd93))


### Bug Fixes

* **app:** close downloads SSRF and lifecycle holes found in review ([5c7ad51](https://github.com/mikeng-io/nora/commit/5c7ad51a5e979982c490ed32ffa7699093d96643))
* **app:** downloads round 2 — cancel during DNS, write-storm guard, named volume ([6cdc2ea](https://github.com/mikeng-io/nora/commit/6cdc2ea4dc0850dab879a038fa1a1a76e8bbe781))

## [7.2.0](https://github.com/mikeng-io/nora/compare/v7.1.2...v7.2.0) (2026-10-27)


### Features

* **standing:** retain each turn's exchange with its disclosure requirements ([68d5101](https://github.com/mikeng-io/nora/commit/68d5101e4bc8f240058e45e7edc4be29530813ee))


### Bug Fixes

* **profile:** bound collective source inputs and allow refusal repair ([2fe0e69](https://github.com/mikeng-io/nora/commit/2fe0e699c852912fa2265a196d006ceda49b6d25))
* **profile:** leave the collective repair call room for non-source context ([cc1fe22](https://github.com/mikeng-io/nora/commit/cc1fe2271f9421ae57a0600b3e5852bd07b34b62))
* **standing:** preserve turn citation restrictions and revision evidence ([5372baf](https://github.com/mikeng-io/nora/commit/5372baf5e8c38027ae7ae5012386bfbb9ebefc19))

## [7.1.2](https://github.com/mikeng-io/nora/compare/v7.1.1...v7.1.2) (2026-10-27)


### Bug Fixes

* **record:** clarify extraction time objects and label failure stages ([b298c51](https://github.com/mikeng-io/nora/commit/b298c51dc16535e5662ada11284ff70d03f5ce8a))

## [7.1.1](https://github.com/mikeng-io/nora/compare/v7.1.0...v7.1.1) (2026-10-27)


### Bug Fixes

* **openwiki:** normalize gateway completion IDs and retain safe failure diagnostics ([f2b5746](https://github.com/mikeng-io/nora/commit/f2b57465e5e41f3389fc6dad43da66ba786cdc2b))

## [7.1.0](https://github.com/mikeng-io/nora/compare/v7.0.0...v7.1.0) (2026-10-27)


### Features

* **topology:** give rooms unique names and richer directory entries ([18d0915](https://github.com/mikeng-io/nora/commit/18d0915f897ef5713d0ae1c3d13a2b8cf0f2ab80))


### Bug Fixes

* **topology:** keep the room list when a culture read fails ([26e146f](https://github.com/mikeng-io/nora/commit/26e146f14be34eb08199e79e8357c5fc51caa133))

## [7.0.0](https://github.com/mikeng-io/nora/compare/v6.8.7...v7.0.0) (2026-10-27)


### ⚠ BREAKING CHANGES

* **config:** name memory configuration by its role ([ea36e50](https://github.com/mikeng-io/nora/commit/ea36e5087bf3a36ee4259cc53f4c4305f968deda))


### Bug Fixes

* **record:** preserve upgrade constraint names while restoring downgrade names ([404eb79](https://github.com/mikeng-io/nora/commit/404eb79c18fc04afecc00e17819eb4e54a69b905))
* **record:** restore original constraint names on extraction downgrade ([c7bc886](https://github.com/mikeng-io/nora/commit/c7bc8863eee2931dfe881f5b954ed4c8e055c79e))


### Changes

* **config:** name memory configuration by its role ([ea36e50](https://github.com/mikeng-io/nora/commit/ea36e5087bf3a36ee4259cc53f4c4305f968deda))

## [6.8.7](https://github.com/mikeng-io/nora/compare/v6.8.6...v6.8.7) (2026-10-27)


### Bug Fixes

* **profile:** guide collective writers to repair refusals and settle ([7974a3d](https://github.com/mikeng-io/nora/commit/7974a3d4dcb03269d33f49748654ff03da02bb4c))

## [6.8.6](https://github.com/mikeng-io/nora/compare/v6.8.5...v6.8.6) (2026-10-26)


### Bug Fixes

* **profile:** wake when new messages reach the batch threshold ([5c4d9e6](https://github.com/mikeng-io/nora/commit/5c4d9e6ed90918b5a3a2ac0fba6e3631cb16723e))


### Security

* **deps:** bump opentelemetry-api ([2f693dd](https://github.com/mikeng-io/nora/commit/2f693dd1fc93329bd3fae5e3b6d77ce206a7229a))

## [6.8.5](https://github.com/mikeng-io/nora/compare/v6.8.4...v6.8.5) (2026-10-26)


### Security

* **deps:** bump dompurify ([45b146b](https://github.com/mikeng-io/nora/commit/45b146b2e15ace20baec8f808e0bd98947fa4985))

## [6.8.4](https://github.com/mikeng-io/nora/compare/v6.8.3...v6.8.4) (2026-10-26)


### Changes

* **visuals:** use 2D Nora art outside 3D modeling ([c5060af](https://github.com/mikeng-io/nora/commit/c5060aff5018e05a518fdfa7254f0adb4a902701))

## [6.8.3](https://github.com/mikeng-io/nora/compare/v6.8.2...v6.8.3) (2026-10-25)


### Changes

* **visuals:** unify Mini Nora eyes and inventory visual assets ([ef324b3](https://github.com/mikeng-io/nora/commit/ef324b30f3e22921107f6c8c3fb23d0e79eced06))

## [6.8.2](https://github.com/mikeng-io/nora/compare/v6.8.1...v6.8.2) (2026-10-25)


### Bug Fixes

* **profile:** name a room by its policy label, never its platform conversation id ([1483383](https://github.com/mikeng-io/nora/commit/1483383bf9ad71c710f80b2a89ecb92af9e4ed96))

## [6.8.1](https://github.com/mikeng-io/nora/compare/v6.8.0...v6.8.1) (2026-10-25)


### Changes

* **egress:** disable optional content filters by default ([9ed6675](https://github.com/mikeng-io/nora/commit/9ed6675743c58300301cdfd92080b24b7e8ce65d))

## [6.8.0](https://github.com/mikeng-io/nora/compare/v6.7.0...v6.8.0) (2026-10-25)


### Features

* **record:** write message readings for new arrival batches ([35f68cd](https://github.com/mikeng-io/nora/commit/35f68cdc3583430e1738f0cd9f198848df790a71))


### Bug Fixes

* **record:** count reported reading tokens during ledger outages ([6470db5](https://github.com/mikeng-io/nora/commit/6470db5a270d68021089a00bafc017a5b12e7901))
* **record:** integrate readings with context and schema contracts ([dbb58d9](https://github.com/mikeng-io/nora/commit/dbb58d9edf6d4e4fd16159565e88b66a5d818fe3))
* **record:** preserve source control characters through assembly ([771aa22](https://github.com/mikeng-io/nora/commit/771aa22d0a377a5e710a6aa81409f47f74a3c0bd))

## [6.7.0](https://github.com/mikeng-io/nora/compare/v6.6.16...v6.7.0) (2026-10-23)


### Features

* **version:** list published releases and read exact release notes ([d050e43](https://github.com/mikeng-io/nora/commit/d050e436b77f7218b0e6b813a348b7044a5693aa))


### Bug Fixes

* **version:** read named release notes without listing ([b70352d](https://github.com/mikeng-io/nora/commit/b70352d66b546fe346ab575c7eff82dfc17d8cce))
* **version:** satisfy release tool gate checks ([e2f312a](https://github.com/mikeng-io/nora/commit/e2f312ab56e15864a76ae25ec4e0c12a4c665b5e))


### Changes

* **version:** read releases from the shipped manifest ([0077c11](https://github.com/mikeng-io/nora/commit/0077c11540b969777928a5f7c7b0f695e3ef98f2))

## [6.6.16](https://github.com/mikeng-io/nora/compare/v6.6.15...v6.6.16) (2026-10-23)


### Bug Fixes

* **security:** preserve newer sign-ins and refuse unsafe OAuth state ([6812a6f](https://github.com/mikeng-io/nora/commit/6812a6f1ac3383c035a8b4c9d75a95c2c24639f2))


### Security

* **hardening:** keep local state private and isolate eval and portal sessions ([837d5bf](https://github.com/mikeng-io/nora/commit/837d5bf977049fbe3afa468eee49d6def0b3bdf5))

## [6.6.15](https://github.com/mikeng-io/nora/compare/v6.6.14...v6.6.15) (2026-10-23)


### Bug Fixes

* **voice:** preserve valid audio and enforce configured guild admission ([1cf9f01](https://github.com/mikeng-io/nora/commit/1cf9f0177b4b34e52c4b2a62b05182b12b1185a0))


### Security

* **voice:** authenticate the voice event route and dispose a discarded core's sweep timer ([e5ecee6](https://github.com/mikeng-io/nora/commit/e5ecee602adf12e0554cc5e672e11de8be981d46))
* **voice:** authenticate voice ingress and bound retained work ([e8e23e8](https://github.com/mikeng-io/nora/commit/e8e23e8a05a1196f1eb1d603f635e8ccac28795c))

## [6.6.14](https://github.com/mikeng-io/nora/compare/v6.6.13...v6.6.14) (2026-10-23)


### Security

* **bridge:** authenticate the alert bridge, bound inbound bodies and streams ([eba96b2](https://github.com/mikeng-io/nora/commit/eba96b29667f32f55e7b777ecef0a0d7d16a4add))
* **bridge:** bound refused bodies, drop the stream lifetime, scrub an obsolete cookie paste ([3bfa9f1](https://github.com/mikeng-io/nora/commit/3bfa9f1fd1e6204c0b0a9d6994ac0f5c184b0704))
* **bridge:** leave a cookie paste the bridge did not consume alone ([ecc985d](https://github.com/mikeng-io/nora/commit/ecc985d11662ffdeecb44c7d9a9e9e127427be51))
* **bridge:** scrub a cookie paste only when it repeats the jar's session ([06a1b89](https://github.com/mikeng-io/nora/commit/06a1b89dd9ee371c642157d2f3c4aa7594bee181))
* **bridge:** the session probe sends the bridge bearer, and a newer cookie paste is kept ([4ed52e8](https://github.com/mikeng-io/nora/commit/4ed52e89fbc2451ec31ced0eef84c055c3ccbc4f))

## [6.6.13](https://github.com/mikeng-io/nora/compare/v6.6.12...v6.6.13) (2026-10-23)


### Security

* **computer:** verify Chrome revocation before exposing CDP ([62076ca](https://github.com/mikeng-io/nora/commit/62076ca18ed7cc3884e07b90021beca432392c8f))

## [6.6.12](https://github.com/mikeng-io/nora/compare/v6.6.11...v6.6.12) (2026-10-23)


### Security

* **build:** patch emSign trust in installers and deployment fetches ([ccfdfea](https://github.com/mikeng-io/nora/commit/ccfdfea7f3f9eab2d345ec7767f3212366785146))

## [6.6.11](https://github.com/mikeng-io/nora/compare/v6.6.10...v6.6.11) (2026-10-23)


### Security

* **voice:** contain spike WAV output for 8764_82704 ([8fb6e73](https://github.com/mikeng-io/nora/commit/8fb6e73c666e38e055dc74fb26e9a99d28a249a2))

## [6.6.10](https://github.com/mikeng-io/nora/compare/v6.6.9...v6.6.10) (2026-10-23)


### Security

* **asserts:** raise, not assert, where python -O would strip the check ([8ce4e37](https://github.com/mikeng-io/nora/commit/8ce4e37762f9303cd1ac52400e9111277cce4c1a))
* **sidecar:** contain the guild state file name under STATE_DIR ([e2894bb](https://github.com/mikeng-io/nora/commit/e2894bbb8ba3ce63553d29f6ae0eaa50e81960ab))
* **sidecar:** read the state file without following a link and create its temp file exclusively ([d60231d](https://github.com/mikeng-io/nora/commit/d60231d211238bef32e1286c926d7ce2b35a1ce3))

## [6.6.9](https://github.com/mikeng-io/nora/compare/v6.6.8...v6.6.9) (2026-10-23)


### Security

* **site:** allow only the page's own inline scripts by hash instead of 'unsafe-inline' ([efa0bd1](https://github.com/mikeng-io/nora/commit/efa0bd1c477ad354dc0d745a1e72862749a1c34a))

## [6.6.8](https://github.com/mikeng-io/nora/compare/v6.6.7...v6.6.8) (2026-10-23)


### Security

* **deps:** bump the base-images group across 2 directories with 2 updates ([eb5742a](https://github.com/mikeng-io/nora/commit/eb5742aca862cdd50e730d19c2b695252b8aba71))

## [6.6.7](https://github.com/mikeng-io/nora/compare/v6.6.6...v6.6.7) (2026-10-23)


### Bug Fixes

* **agent:** declare the requester on the DocumentPublisher read protocol ([755be46](https://github.com/mikeng-io/nora/commit/755be4628cf60b5eea445c496e25af317c78b1a4))


### Security

* **authz:** bound and parallelise the document reads behind subagent_list ([3887883](https://github.com/mikeng-io/nora/commit/388788350bb68c471bc84c23d7fc322d1f7348b7))
* **authz:** re-check grants at delivery, read, revise and relay ([7c7bb31](https://github.com/mikeng-io/nora/commit/7c7bb31cc6737a8fde60d6c3c3d5ea673efdb106))
* **authz:** show a sub-agent document only where its audience reads it ([556b8c5](https://github.com/mikeng-io/nora/commit/556b8c557994b31554e748e8c6cd9adefa5b0ce9))
* **authz:** title a sub-agent result document for the viewer, never the requester ([2d8664a](https://github.com/mikeng-io/nora/commit/2d8664a68e7ab5a402376494f5305f4b49e6cd0d))
* **documents:** list the visible documents before the limit, not after it ([d5b95c9](https://github.com/mikeng-io/nora/commit/d5b95c9ac3a51b8871bb2e6b65c9f6c7e130c0f0))

## [6.6.6](https://github.com/mikeng-io/nora/compare/v6.6.5...v6.6.6) (2026-10-23)


### Security

* **agent:** bound model tool batches by one process-wide in-flight limit ([d088561](https://github.com/mikeng-io/nora/commit/d088561c0548342769c8fc3b6bbefaff0a34e29e))
* **agent:** count a clip whose row failed to write against the cap in-process ([ce3c45d](https://github.com/mikeng-io/nora/commit/ce3c45d040e00efa73772884661dedf4dc6e4987))
* **agent:** give each MCP server one aggregate budget across its tools ([8a79857](https://github.com/mikeng-io/nora/commit/8a798572fa67ca94e710d314f00fe3fced0e5d83))
* **agent:** hold a cancelled clip write and reconcile past a failing row ([9587bff](https://github.com/mikeng-io/nora/commit/9587bff74006f1857cf978f29e741d8f579c00ab))
* **agent:** hold the pass ceiling for a parallel Dreamer batch in before-tool ([31292d4](https://github.com/mikeng-io/nora/commit/31292d4e095f223bc5232be5f5770922caa2f4f0))
* **agent:** make the browse task's terminal outcome one-way ([0891347](https://github.com/mikeng-io/nora/commit/0891347df152e73f7fcb229596fd02ca15291641))
* **agent:** reconcile held video rows before each cap read, count only today's ([029423f](https://github.com/mikeng-io/nora/commit/029423fb72b424a5ea38434ab0f99dfa31622533))
* **agent:** reserve tool slots for user turns so background work cannot starve them ([198972e](https://github.com/mikeng-io/nora/commit/198972edf9ce4c5cfef7efa5b34274607e3addd6))
* **browser:** check the read-only action policy before each page input ([945c7f2](https://github.com/mikeng-io/nora/commit/945c7f2ae15f6a47e8da249131734a49d8f4af64))

## [6.6.5](https://github.com/mikeng-io/nora/compare/v6.6.4...v6.6.5) (2026-10-23)


### Security

* **egress:** a bearing on both numbers of a pair is a coordinate ([6a2093a](https://github.com/mikeng-io/nora/commit/6a2093a99a7145a16d28baa4e66820ca22e593a4))
* **egress:** a comma or slash pair of two-digit parts is a coordinate ([a3a418e](https://github.com/mikeng-io/nora/commit/a3a418ecfe3c3235bd91c4e8b0e21e66be0d1c55))
* **egress:** a lone decimal is a coordinate only after a degree sign ([e7bfdfa](https://github.com/mikeng-io/nora/commit/e7bfdfad13d3304e6d8e5c66119de4ea79255043))
* **egress:** coordinate pairs, phone separators, invisible marks and labels ([15a894d](https://github.com/mikeng-io/nora/commit/15a894da8e4f05f1c75fff0b33ce8a9b99af5827))
* **egress:** reply guard catches separated coordinates, short numbers and invisible characters ([e67e300](https://github.com/mikeng-io/nora/commit/e67e3006f6a6618c0fb2b9d424963c74ef40ea4e))
* **memory:** the packet screens each person name before the model reads it ([4740adc](https://github.com/mikeng-io/nora/commit/4740adc314657275942ae7194f48b67a190dc54f))
* **summons:** a refused disclosure clears its staged text, and a 503 stays ambiguous ([da5d5f2](https://github.com/mikeng-io/nora/commit/da5d5f2b60ee84af7ab18d70603d32d8c403f4a3))
* **summons:** the public comment body is checked after its last transform ([2f15fa3](https://github.com/mikeng-io/nora/commit/2f15fa3189abba25426b133bc555c1744b39f979))

## [6.6.4](https://github.com/mikeng-io/nora/compare/v6.6.3...v6.6.4) (2026-10-22)


### Security

* **build:** pin every base image to a digest and let Dependabot keep them current ([3ce8640](https://github.com/mikeng-io/nora/commit/3ce86406bea0c61a003bc12fc37a950691af0a88))

## [6.6.3](https://github.com/mikeng-io/nora/compare/v6.6.2...v6.6.3) (2026-10-22)


### Security

* **deps:** pin patched undici, pino, dompurify, es-module-lexer and vitest ([31b2579](https://github.com/mikeng-io/nora/commit/31b2579daa420deeee7a9c4141e13d97e3900f48))

## [6.6.2](https://github.com/mikeng-io/nora/compare/v6.6.1...v6.6.2) (2026-10-22)


### Security

* **deps:** bump deploy/stt lock past seven Aikido medium advisories ([74747d3](https://github.com/mikeng-io/nora/commit/74747d329e438fdcd86b29e7969ff78b638bf172))

## [6.6.1](https://github.com/mikeng-io/nora/compare/v6.6.0...v6.6.1) (2026-10-22)


### Bug Fixes

* **security:** close the Aikido high-triage review findings ([142e275](https://github.com/mikeng-io/nora/commit/142e2759e59cb8722c53a0f5d4056427c34e6a7e))
* **security:** quarantine unresolved events and keep bridge tokens off argv ([5cbda28](https://github.com/mikeng-io/nora/commit/5cbda28d38ecf52490d106e1519a593fcd3366f1))


### Security

* **bridge:** require a bearer token on every transport route ([542d4aa](https://github.com/mikeng-io/nora/commit/542d4aaa9196fd788c15f539c5ad022c701d11de))
* **cognition:** scope event reads to the unit and refuse ambiguous room ids ([4e1d70a](https://github.com/mikeng-io/nora/commit/4e1d70affeeba9d01b21fe10338e18e2dfdcc95c))
* **computer:** stage restores outside the workspace tree ([7ef970a](https://github.com/mikeng-io/nora/commit/7ef970a5a646bba4b28b06afca9cd498245d9c85))
* **deps:** update the Instagram bridge to Go 1.27.3 ([71927c5](https://github.com/mikeng-io/nora/commit/71927c5ce332708a14fb835c31d52df2da3af8f1))
* **web:** send CSP and HSTS and run the site as non-root ([ff7a383](https://github.com/mikeng-io/nora/commit/ff7a383d23085112eed8fd09821cc6563baa9dcc))

## [6.6.0](https://github.com/mikeng-io/nora/compare/v6.5.1...v6.6.0) (2026-10-22)


### Features

* **character:** compose structured cards from dated source evidence ([bf7bd55](https://github.com/mikeng-io/nora/commit/bf7bd55c3202af7d4ace2c6fb5ca20008bdcf141))


### Bug Fixes

* **character:** bind collective location reads to cited subjects ([b5fb271](https://github.com/mikeng-io/nora/commit/b5fb271b4fd7b65c87d1e2d4337ffbe9894fc006))
* **character:** bound routine history and filter Cognition location lines ([bd46c0b](https://github.com/mikeng-io/nora/commit/bd46c0b6e5b09eb4e1564c2e919f626f7f9ad3cd))
* **character:** retain historical routines and settle unchanged revisions ([9248715](https://github.com/mikeng-io/nora/commit/924871523146d0ecb8cac846a26684fef559c45e))
* **deploy:** retain private failures and retry safe preflight ([cc3ca23](https://github.com/mikeng-io/nora/commit/cc3ca23b497bfd4fb66c4d512278ea4aeb08dd63))
* **snapshot:** annotate the sequence maximum SQL expression ([3e6639e](https://github.com/mikeng-io/nora/commit/3e6639ec3c4a8ba71fb940a1ceb8dd2113e86ee6))


### Security

* patch STT dependency, quote snapshot identifiers and add CSP ([d396646](https://github.com/mikeng-io/nora/commit/d396646c4029961a5a1261b93244509c67fa3952))

## [6.5.1](https://github.com/mikeng-io/nora/compare/v6.5.0...v6.5.1) (2026-10-22)


### Security

* **containers:** patch Prometheus and complete runtime validation ([9d64b46](https://github.com/mikeng-io/nora/commit/9d64b468ef5b0d93a18bb77a1cdad0254ced03e3))
* **containers:** upgrade Node services to supported Node 24 ([c0faa25](https://github.com/mikeng-io/nora/commit/c0faa251ff3035a3ed018d452d8be280b02a4dc0))

## [6.5.0](https://github.com/mikeng-io/nora/compare/v6.4.2...v6.5.0) (2026-10-21)


### Features

* **computer:** share group workspaces and browser state across each unit ([d54cea5](https://github.com/mikeng-io/nora/commit/d54cea5ce662a9d82bbab808bed680ec175e2b48))


### Bug Fixes

* **computer:** preserve rollback profiles and refuse interrupted retirement plans ([a51ddb8](https://github.com/mikeng-io/nora/commit/a51ddb8d48f63af6e5230252932093bedfe9a218))
* **computer:** retire verified migration quarantine and stop before rollback ([a086c11](https://github.com/mikeng-io/nora/commit/a086c11b3771aec8c7a300ee444a86b302fe7860))
* **deps:** patch certifi and Vite security vulnerabilities ([517edcf](https://github.com/mikeng-io/nora/commit/517edcf51cd1d355910fc316f79c6bb67ab1bdfe))
* **voice-lab:** require STT_URL and surface curl failures ([bfee4fc](https://github.com/mikeng-io/nora/commit/bfee4fc48f1d792aa50aa54bfdce12dec200386e))


### Security

* **deps:** override vulnerable Pillow and PyNaCl caps ([ea763e5](https://github.com/mikeng-io/nora/commit/ea763e5bf508a611069b73fe33b8e56f7e7c0d69))

## [6.4.2](https://github.com/mikeng-io/nora/compare/v6.4.1...v6.4.2) (2026-10-21)


### Bug Fixes

* **persona:** keep rollup source reads within their timeout ([e55ba7d](https://github.com/mikeng-io/nora/commit/e55ba7df6332dc3be2919813f87fad645db1b8a0))
* **social:** finish empty terminal pages after a cursor ([a948571](https://github.com/mikeng-io/nora/commit/a94857117db1696c380ce6676d181b91d5864db6))
* **social:** retry empty backfills when the profile reports posts ([0ea6c58](https://github.com/mikeng-io/nora/commit/0ea6c5830bc87c2c235ce987a444e7cb7c98543a))
* **social:** stop retrying private grids Nora does not follow ([027b715](https://github.com/mikeng-io/nora/commit/027b715467651dab1064e0a2f7a68278de3962b4))

## [6.4.1](https://github.com/mikeng-io/nora/compare/v6.4.0...v6.4.1) (2026-10-20)


### Bug Fixes

* **wiki:** render Mermaid diagrams in the public guides ([7b463e9](https://github.com/mikeng-io/nora/commit/7b463e926ee48f490da3662a2e16e58d4a8aefd0))

## [6.4.0](https://github.com/mikeng-io/nora/compare/v6.3.1...v6.4.0) (2026-10-20)


### Features

* **wiki:** publish technical guides with a Nora landing page ([363716f](https://github.com/mikeng-io/nora/commit/363716ffe609992c2bf61d02405be8ba4435b1b6))


### Bug Fixes

* **memory:** consider authored transport metadata when retaining observations ([e283c65](https://github.com/mikeng-io/nora/commit/e283c65556311d8974f562968b16c980aabbd22f))
* **memory:** preserve unspecified participants in plural reports ([898a813](https://github.com/mikeng-io/nora/commit/898a8139220b3ad94e01819a1b2962d037fbb74b))
* **memory:** retain qualified reports and observed transport evidence ([f10a64e](https://github.com/mikeng-io/nora/commit/f10a64e13c7aa33fe3b89c3d264fcb10cacb45af))
* **wiki:** keep Ollama completion IDs unique during generation ([ec9dffd](https://github.com/mikeng-io/nora/commit/ec9dffdc4f466723ae5288413a8af21e108d3d20))
* **wiki:** preserve verification when resuming interrupted generation ([e81320a](https://github.com/mikeng-io/nora/commit/e81320a289d049a6d2942228e4ecc1dfa9e14db0))

## [6.3.1](https://github.com/mikeng-io/nora/compare/v6.3.0...v6.3.1) (2026-10-20)


### Bug Fixes

* **memory:** retry one cached-media account through the running Dreamer ([481d8b9](https://github.com/mikeng-io/nora/commit/481d8b9536554f5f2ec1518e8d4bd480f2b96d37))

## [6.3.0](https://github.com/mikeng-io/nora/compare/v6.2.0...v6.3.0) (2026-10-20)


### Features

* **memory:** recover cached media and revised person evidence ([7f6403f](https://github.com/mikeng-io/nora/commit/7f6403fc121be65b61cc2a1d61523b139fae94f3))
* **social:** adapt polling to posting rhythms and list Instagram posts ([31c4c80](https://github.com/mikeng-io/nora/commit/31c4c809ffb4cd7c29aa388f6bf439e2eca43a8f))
* **social:** import full history for opted-in members ([5950e13](https://github.com/mikeng-io/nora/commit/5950e13b78a6550cf47f43e7da08eb4738641b7e))


### Bug Fixes

* **deploy:** share the host lock outside container sticky tmp ([efd3099](https://github.com/mikeng-io/nora/commit/efd30995aa61dcd9284b9b08414bfc39e1d345c3))
* **deploy:** share the host lock outside container sticky tmp ([2606774](https://github.com/mikeng-io/nora/commit/260677497bd781c9ba6060f314770320677af1c3))
* **memory:** bound the initial cached-reading recovery sweep ([aae84e7](https://github.com/mikeng-io/nora/commit/aae84e721abb6a1a28efefb8cffb2a1f3c37ce56))
* **memory:** deliver rooted rollups and edits past consumed messages ([c0483be](https://github.com/mikeng-io/nora/commit/c0483bed734aa1cbb13dd580f854466cee76f921))
* **memory:** preserve historical source boundaries and rooted inputs ([d4db2fc](https://github.com/mikeng-io/nora/commit/d4db2fc5b1d6cea92989d777bb42b1eb2f1cea84))
* **memory:** preserve writer receipts for revised source packets ([e6283b3](https://github.com/mikeng-io/nora/commit/e6283b3e8f5459d7d9ebef2f0dc4d53414206a31))
* **memory:** render cached attachments missing legacy caption handles ([1a800ba](https://github.com/mikeng-io/nora/commit/1a800ba292117ae9f6b7e4524bff0ed57c5c1123))
* **memory:** retain subject response roots and question context ([e11242a](https://github.com/mikeng-io/nora/commit/e11242a317f4f8f32123481b0672597282d97ac8))
* **persona:** clarify cached attachment text as deduction premises ([9f7c912](https://github.com/mikeng-io/nora/commit/9f7c912e7760a05962a42468cc0c87d50c9edc8f))


### Security

* **deps:** patch critical dependencies and simplify public contributions ([74aff57](https://github.com/mikeng-io/nora/commit/74aff5715a8b370709be1400fa51e719a0ba3daf))
* **deps:** patch vulnerable dependencies across Nora services ([7796727](https://github.com/mikeng-io/nora/commit/77967278920943662f2090f4796c2ba47131ec23))


### Changes

* **web:** use Nora's selected portrait for repository and app icons ([c121330](https://github.com/mikeng-io/nora/commit/c1213308f3ae38b078f429fd43fb954a90101c33))

## [6.2.0](https://github.com/mikeng-io/nora/compare/v6.1.0...v6.2.0) (2026-10-19)


### Features

* **persona:** preserve explicitly stated additional identity attributes ([c4fce2d](https://github.com/mikeng-io/nora/commit/c4fce2da36923eacbc24627f7497ad781b185a75))
* **persona:** retain typed identity and resume historical recovery ([534f2ae](https://github.com/mikeng-io/nora/commit/534f2ae624803fad1dbf804d99f38fae9e272d7f))


### Bug Fixes

* **evals:** bind persona coverage to its original census ([fdfe705](https://github.com/mikeng-io/nora/commit/fdfe7056df0b9ed30a1c5b2a669331d86d37ef9c))
* **evals:** bind persona coverage to the complete original evidence ([475fc28](https://github.com/mikeng-io/nora/commit/475fc28206c18efd660e41955e79cda7fd227715))
* **evals:** clarify coverage JSON output and accept complete legacy objects ([cb13da7](https://github.com/mikeng-io/nora/commit/cb13da7c784d076b1d614d36fe726ffb0f0226b0))
* **evals:** coverage accepts complete JSON fences and requests low reasoning ([96d3c6e](https://github.com/mikeng-io/nora/commit/96d3c6e82bed5ef56f01ae5ad566fb30241895f5))
* **evals:** exclude restored rows from persona writer stimuli ([01d5282](https://github.com/mikeng-io/nora/commit/01d528214205f2353257be7dbe6311ec1d7850b3))
* **evals:** include declared evidence in persona writer sessions ([5d09b02](https://github.com/mikeng-io/nora/commit/5d09b02fecf19303cea500f655e8ec555b5613e1))
* **evals:** render readable source times for coverage judgments ([360e857](https://github.com/mikeng-io/nora/commit/360e857cba0564e42ad5d4e2f64b4e2328622812))
* **persona:** enforce disclosure and rendering switches on every read ([f17728b](https://github.com/mikeng-io/nora/commit/f17728bb97bdb3aca3bfc05c4b76e0a763f24d5f))
* **persona:** keep qualified plans out of settled identity claims ([d6b4fb1](https://github.com/mikeng-io/nora/commit/d6b4fb1287ca26e4bf3cb0e5eb765e7f951a783b))
* **persona:** preserve provenance for equivalent numeric attributes ([3caeec4](https://github.com/mikeng-io/nora/commit/3caeec432b13e125b03524de0727bf56188aad3f))
* **persona:** preserve source units for stated age and height ([2e10094](https://github.com/mikeng-io/nora/commit/2e10094f5bb2321c48f9d4309a86e25a749f7700))
* **persona:** preserve unit progress and resolved relationship targets ([9d310ad](https://github.com/mikeng-io/nora/commit/9d310add7371986f141f61fedd74199b1d394552))
* **persona:** retain grounding when rewording identity facts ([316536f](https://github.com/mikeng-io/nora/commit/316536f07f2e44f80493b14fec9ed63ff7a41ac0))

## [6.1.0](https://github.com/mikeng-io/nora/compare/v6.0.0...v6.1.0) (2026-10-19)


### Features

* **app:** Plans shows every event in the rooms you are in ([a15aaf3](https://github.com/mikeng-io/nora/commit/a15aaf3be7e60474e9d4ce6c2b791b1aed5421e6))
* **character:** read and cite a member's social items as evidence about them ([52fce44](https://github.com/mikeng-io/nora/commit/52fce44fdc8e4021d65f3b7d071eebf7b217eef7))
* **character:** read and cite a member's social items as evidence about them ([0ad9156](https://github.com/mikeng-io/nora/commit/0ad9156928e1eb18ea55b9394a6931e038d0157e))
* **cognition:** read a person's social items, with what each shows, in Cognition ([c3fbcb0](https://github.com/mikeng-io/nora/commit/c3fbcb07566493a04dfb7f4e29c50443b7dc229c))
* **cognition:** read a person's social items, with what each shows, in Cognition ([22e92eb](https://github.com/mikeng-io/nora/commit/22e92eb3e957dc3d15b64db3367c67ea12ab6a7d))
* **evals:** measure the memory graph surface on each sandbox's own index with real vectors ([357f6b0](https://github.com/mikeng-io/nora/commit/357f6b04dadbc8f61a889fd31c1c4111bb5888cc))
* **instagram-bridge:** list each post's and reel's likes, comments and reposts, and whether the author hid its likes ([13e03b6](https://github.com/mikeng-io/nora/commit/13e03b6eb80ae5fc2989049db1b87afb713c20e8))
* **memory:** a search near a district finds the events and outings that lie in it ([08c0700](https://github.com/mikeng-io/nora/commit/08c070097ab99500f06e88eed3f294e4413b1de7))
* **memory:** cut memory_search's answer by a token budget, a score gap and a measured dense floor ([934e7ff](https://github.com/mikeng-io/nora/commit/934e7ff45e2dbfbcfb332da972fc5446c5f4b6f5))
* **memory:** embed index nodes with Qwen3-VL into a two-stage halfvec index (V1) ([bf089d9](https://github.com/mikeng-io/nora/commit/bf089d9531fe21590bbe5c4950c61517a4ef047e))
* **memory:** find a social item by its tagged place where the room may hear where its author was ([83a0bda](https://github.com/mikeng-io/nora/commit/83a0bdacd9d9d2cdacdf7673d0ffeae3afee6e89))
* **memory:** find a social item by its tagged place where the room may hear where its author was ([6042dbf](https://github.com/mikeng-io/nora/commit/6042dbf6d9d9cf3e5c5a0395ab5795426abe3671))
* **memory:** index Instagram social items, person-scoped and opt-out at read ([52a279c](https://github.com/mikeng-io/nora/commit/52a279c26851fe6adafcdb5057c5b50b7f71e32e))
* **memory:** memory_search reaches a note from the messages it cites ([53bbd31](https://github.com/mikeng-io/nora/commit/53bbd31e89b63f48becbb94abd3effcd3c819536))
* **memory:** on the graph memory surface a tag turn carries what her memory holds that the message touches ([6f1b42f](https://github.com/mikeng-io/nora/commit/6f1b42fb606ea603192cd8d473c05d54580cfb84))
* **memory:** seed ask_memory from dense vectors and pinned exact matches (V2) ([ac977ce](https://github.com/mikeng-io/nora/commit/ac977cee58c196963c3b809a0a96b0f278655525))
* **memory:** she keeps a fact someone tells her about a person on the memory graph surface ([8b6d307](https://github.com/mikeng-io/nora/commit/8b6d307408c74755740f545729a99e49aca64ca9))
* **persona:** a member's social item is citable evidence about its author alone, never what a told line cites ([0d13867](https://github.com/mikeng-io/nora/commit/0d13867581bba1041ed9b683bf959fe8a4dabfc2))
* **persona:** mentions, disputes and the hypothesis verdict judge complete the person account ([ea34f4c](https://github.com/mikeng-io/nora/commit/ea34f4cfd3483c1c0d530add65f2aaf66cd4da87))
* **persona:** the Persona adaptor writes each person's typed lines in shadow, with the backfill as its first session ([26c4758](https://github.com/mikeng-io/nora/commit/26c47587b04f5b2b128d29f730b3c459c20a4323))
* **persona:** the room, unit and Nora Persona sessions, in shadow ([a9a0c72](https://github.com/mikeng-io/nora/commit/a9a0c72b7b5aa6f7c841074d2f8a7e0e68f697da))
* **rollup:** count members' social items on each day of the daybook ([ac397a4](https://github.com/mikeng-io/nora/commit/ac397a439b40352b07e338bac8a1230b87b3eab2))
* **social:** a tag the author adds, edits or removes later changes the place Nora searches ([e07cc1f](https://github.com/mikeng-io/nora/commit/e07cc1fcdea88deb9d53de0b2eedbc1eb5baabcd))
* **social:** a tagged place follows the author, changed or removed, and the index shows the current one ([61b1c99](https://github.com/mikeng-io/nora/commit/61b1c99f5fd1eef25b56f8c301941af8ac17101e))
* **social:** back-fill members' past posts and reels, page by page, from spare budget ([a6e16e9](https://github.com/mikeng-io/nora/commit/a6e16e924fe902d2e171cf82823072662217ff35))
* **social:** delete a story frame's bytes a week after it expires once the memory index has embedded it ([f27e6a3](https://github.com/mikeng-io/nora/commit/f27e6a3299e9f93ce859146791c1d2f99f19fa30))
* **social:** delete a story frame's media bytes after it expires, behind a switch ([be8ac5f](https://github.com/mikeng-io/nora/commit/be8ac5f6e84eb377a9cbfac7ba7bcf577d149b6e))
* **social:** perceive members' social items and wake Cognition once per read ([f663470](https://github.com/mikeng-io/nora/commit/f6634702b81074780f19bab4572e1e4de2e43917))
* **social:** poll members' Instagram stories and posts on a ceiling cadence ([b753859](https://github.com/mikeng-io/nora/commit/b753859d3fc1bb23c833ce6f59893a14c6a7212d))
* **social:** record and re-read each post's and reel's likes, comments and reposts, and show them in social_read ([bd29d20](https://github.com/mikeng-io/nora/commit/bd29d201b56f5ba2e13b9324f414b41ed3590279))
* **social:** record the place a post, reel or story frame is tagged with ([e9d5f55](https://github.com/mikeng-io/nora/commit/e9d5f55b60ec7fd9e8b40fed3810ba264a7ce26a))
* **social:** the social stream's source port, Instagram adapter and Record tables ([ffc8970](https://github.com/mikeng-io/nora/commit/ffc89706e0584ef6c335fa64c47c9257d2c86996))
* **tools:** one memory_search verb replaces ask_memory and search_memory_workspace ([72f1565](https://github.com/mikeng-io/nora/commit/72f156550d56ef4fbcf9cbdc3e1430a021b4decf))


### Bug Fixes

* **app:** every plan that is not confirmed wears its status, and a cancelled one exports as cancelled ([83e64e8](https://github.com/mikeng-io/nora/commit/83e64e8bc909807d3db1bd4c247e05672d187c03))
* **app:** the Plans page shows plans when one of them has lapsed ([522c479](https://github.com/mikeng-io/nora/commit/522c479032b0feeb6ceb1218f6fdcbdcfb18203a))
* **arch:** catch single-digit and glued issue numbers, and move orphaned metric comments ([3fd3da4](https://github.com/mikeng-io/nora/commit/3fd3da4e2a64ee84e4d2d7a1d4f82a9f010b0f4c))
* **blob:** rustfs keeps bytes through their whole idle window ([120c879](https://github.com/mikeng-io/nora/commit/120c8791b9c21f8d83beb476eb79d6b4ac81d659))
* **build:** run the bridge step when the gate cannot diff against origin/master ([bfe60d1](https://github.com/mikeng-io/nora/commit/bfe60d113003447fe4848330e5b2ad752ac0a778))
* **character:** a social batch abandoned twice is consumed, the wake floor is the read's time, the budget holds on the rendered block, and redaction closes its gaps ([efd8c15](https://github.com/mikeng-io/nora/commit/efd8c15fcccc4e1b4c40926b901b5bc42dfd8b9f))
* **character:** exclude an opted-out person's items under every id they were recorded under ([0f35d70](https://github.com/mikeng-io/nora/commit/0f35d7027d8e8a16517866debd8897bdcfdeeeec))
* **character:** hand every social item once, bound the block, and redact other people's handles ([f151035](https://github.com/mikeng-io/nora/commit/f151035c953a115a60b822b9ed2615a289888940))
* **character:** read a person's social items under their former ids too ([a8ce92a](https://github.com/mikeng-io/nora/commit/a8ce92a6f87c7d89a8f2590f40f2e207d92dfc4d))
* **character:** redact every @ run and every Instagram link tail, failing closed ([d61ae98](https://github.com/mikeng-io/nora/commit/d61ae98aa9dcadf0dbc2172f990bca09f7683f39))
* **character:** redact every caption handle but the author's own, whatever precedes the @ ([a8f6da5](https://github.com/mikeng-io/nora/commit/a8f6da5519adaeb5f0016659a3be438f4c083924))
* **character:** store the social cursor in a BIGINT and redact handles after CJK or full-width @ ([5db463f](https://github.com/mikeng-io/nora/commit/5db463f5c074d8613152f2d8e83238ab584cd15d))
* **character:** wake on new social items only, bound the block by the session's tokens, and redact handles in readings ([dfc6000](https://github.com/mikeng-io/nora/commit/dfc6000e29e28b68f2c3e22629f40c217b29d8b7))
* **cognition:** a moved reminder that is already firing is refused, and a bracketed note id links ([b829145](https://github.com/mikeng-io/nora/commit/b829145fd24ea3322c7fe18c254a3d8e92c9afe3))
* **cognition:** a note row names only the reminders this session can move or cancel ([4a9256a](https://github.com/mikeng-io/nora/commit/4a9256a6373be0abdafa7153e32681df1816a90a))
* **cognition:** a proactive reminder citing a note by its shown id dies with that note ([228c610](https://github.com/mikeng-io/nora/commit/228c61046a4051431c87c828c473e4b793a47b02))
* **cognition:** a session sees its own pending reminder on the note it is about ([73af463](https://github.com/mikeng-io/nora/commit/73af4630144fd53e5727326d9f572acff1cb2689))
* **cognition:** no tool hands a tag turn's model a person id, and every social reader is built through one helper ([05ba135](https://github.com/mikeng-io/nora/commit/05ba135895b027a2a96f73947fe9056b0680fcbf))
* **cognition:** social_read reads the person its agenda line names ([1895f7f](https://github.com/mikeng-io/nora/commit/1895f7f5845b6d9f5fb646c0307309d60636b883))
* **cognition:** social_read shows the place an item is tagged with now ([331f3e8](https://github.com/mikeng-io/nora/commit/331f3e8324c7ed2683bc7142079452d010b04dc1))
* **evals:** break stage-1 distance ties by id in the SQL two-stage arm, and kill the review's surviving mutants ([e2ac92c](https://github.com/mikeng-io/nora/commit/e2ac92c12d4dda108462404a1d7d11afa00274a9))
* **evals:** two tool_selection routing cases stop failing on wrong expectations ([f223c0d](https://github.com/mikeng-io/nora/commit/f223c0de8c6e9746c54758abc9a875461867a15c))
* **instagram-bridge:** list a member's collaboration posts instead of refusing the page ([463e283](https://github.com/mikeng-io/nora/commit/463e283211e5eff8bae209b2c7b150fb072164be))
* **instagram-bridge:** read a timeline page whose edges arrive with a field_exception beside them ([f011b3b](https://github.com/mikeng-io/nora/commit/f011b3b921b2ac25c9b3c1c104e0df34343b0b8a))
* **instagram-bridge:** read stories through the web app's GraphQL query and list a member's posts and reels ([d844eca](https://github.com/mikeng-io/nora/commit/d844eca9204c5eb498d2d9fb6beb48e864281791))
* **instagram-bridge:** refuse a timeline item whose owner fields name different accounts ([480e2bd](https://github.com/mikeng-io/nora/commit/480e2bdd221a401264799b061bbbf30fa4104842))
* **instagram-bridge:** restore the chan keyword the history scrub rewrote, and build the bridge in the gate ([d10702b](https://github.com/mikeng-io/nora/commit/d10702bfdcae378b6a43dff459261bc270d1aa5b))
* **memory:** a named place's hits survive the gap cut, the budget and the scope, and every area name is screened ([5d3004f](https://github.com/mikeng-io/nora/commit/5d3004fd525acc4d3eafae497aa54c6a45cab3b9))
* **memory:** cap pinned exact hits, case names, and read given-up nodes by their words ([c7139fa](https://github.com/mikeng-io/nora/commit/c7139fa087a27b648053ed2a5b5023f843679c5f))
* **memory:** find a line still waiting for its vector by its words, and answer partial only on a real backlog ([d160e91](https://github.com/mikeng-io/nora/commit/d160e91c2d3901c1c707aa16478253d3ac93fe97))
* **memory:** find an old social post memory_search matched, and end its answer only when nothing strong is left ([d38fb29](https://github.com/mikeng-io/nora/commit/d38fb29b46cfa1eb8e5d4efe46ed3a4e36c14909))
* **memory:** keep label-only social items unembedded and never default the opt-out ([d12fa28](https://github.com/mikeng-io/nora/commit/d12fa2810859b84b2afda4506ee5474ad44c4985))
* **memory:** keep memory_search's floor off a date-windowed question, so the line it asks about is still found ([0cc3207](https://github.com/mikeng-io/nora/commit/0cc32072fba290a8dd1c7195932853e3deb2a6dc))
* **memory:** keep the cosine floor on seeds so a hop still reaches an episode ([9ca0e17](https://github.com/mikeng-io/nora/commit/9ca0e17b103283b626390c66c091ae17c179a37c))
* **memory:** kinds narrow the seeds and the answer, not the hops ([e673515](https://github.com/mikeng-io/nora/commit/e673515c6fe4526e3533e0621024fcd65de900ea))
* **memory:** measure a node's wait from when its vector became owed, and never call an unreadable node fresh ([85c6328](https://github.com/mikeng-io/nora/commit/85c6328a434c35fb0e38a862afb9548ed7b9a03c))
* **memory:** no embedding input can wedge the worker, and the server runs the measured flags ([ebda388](https://github.com/mikeng-io/nora/commit/ebda388dd530b83f394ce2bb6701b14a4c2da4b5))
* **memory:** send images at the size the bake-off measured, not 1920 tokens ([c781c13](https://github.com/mikeng-io/nora/commit/c781c1399d9ea403750b35dd9d5864a5d2a9d55c))
* **memory:** the pre-fetch reads the graph's clock, is bounded and guarded, and pins at most PINNED_LIMIT pictures ([cabbf57](https://github.com/mikeng-io/nora/commit/cabbf5756ccee23678fb83ebfc38366c6952bf14))
* **migrations:** chain the watermark BIGINT migration after the social location node as 0114 ([8cf6419](https://github.com/mikeng-io/nora/commit/8cf6419792b8abfe7d61178b7affc96cae653776))
* **migrations:** reparent 0119_social_item_count onto the landed 0118_place_area ([4511902](https://github.com/mikeng-io/nora/commit/4511902cd216ffeaadf54e38c66cd9ebb0aaf1d1))
* **persona:** an account the verdict keys lost is code's unknown, never the model's empty-window call ([71eca0c](https://github.com/mikeng-io/nora/commit/71eca0c8501df0e5599011b5711fc891296a31cb))
* **rollup:** a member seen only through their posts starts no silence run ([93b1d15](https://github.com/mikeng-io/nora/commit/93b1d15ef93dba670b364ca2433fd1bf4e9270f7))
* **social:** a bridge outage no longer ends a member's back-fill ([8dbdea4](https://github.com/mikeng-io/nora/commit/8dbdea45cd8badc57e2c945c2db2c8d90844f2a1))
* **social:** a malformed location tag is no location, never a refused page or story ([1c7bdf3](https://github.com/mikeng-io/nora/commit/1c7bdf3c8256c7e9e0ac1e6f74dcd67e47b6b729))
* **social:** a restart that cannot read the login's history retries instead of forgetting a halt ([d5a10f1](https://github.com/mikeng-io/nora/commit/d5a10f10b875d9dd9a5fa5ec4fd48470dcdcabf6))
* **social:** a story read with no usable frame advances the marker, and counts advance only once their list read completes ([39fbed1](https://github.com/mikeng-io/nora/commit/39fbed140a9844859174db9d18579646660179c3))
* **social:** an opted-out person's items stay out under every id they were recorded under ([f8a52f6](https://github.com/mikeng-io/nora/commit/f8a52f612a1c1536b29684e348dad64f85fceb6f))
* **social:** an unreadable place is unknown, never a removed tag, and a halt stops the re-walk ([46a729e](https://github.com/mikeng-io/nora/commit/46a729ea1b7c61c924d107b33862cf2763384221))
* **social:** keep set-aside bytes across a crash and date a tombstone before its deletion ([b339f27](https://github.com/mikeng-io/nora/commit/b339f27faf07272526819e3eed7d3097d4aa00ea))
* **social:** keep the poller's halt, back-off and budget across a failed row and a restart ([c855d7f](https://github.com/mikeng-io/nora/commit/c855d7f57be1a29ba6e05d4dcea84dcd3737f27f))
* **social:** raise a read's stimulus only within two days of it, and charge a video's text pass ([93ec170](https://github.com/mikeng-io/nora/commit/93ec170a58c7a1a3dce35f3e60e6cf5bc5cb45dc))
* **social:** record listed posts and reels from the list itself, with their media ([27fd4f2](https://github.com/mikeng-io/nora/commit/27fd4f2d9b34f1096946e241e6c26fdecf24ce54))
* **social:** renumber the back-fill migration after the memory index's 0111 ([8f92cd0](https://github.com/mikeng-io/nora/commit/8f92cd0658e71f66693feec2e89354f0341f9d20))
* **social:** the back-fill leaves new posts to the poll and gives up a cursor that keeps failing ([7ce45a2](https://github.com/mikeng-io/nora/commit/7ce45a296488387435d7ef35d6f3ba36c45cce25))
* **tools:** memory_search keeps a room turn in its own channel when the index is off ([f441701](https://github.com/mikeng-io/nora/commit/f441701f85a74c3b8124e83796bea3ba102b5869))
* **tools:** memory_search says unavailable for a person this room does not list ([49d502e](https://github.com/mikeng-io/nora/commit/49d502e828bbe769d9a000733d5ce65261198a38))
* **tools:** memory_search searches the unit only for the cognition session ([8e33c98](https://github.com/mikeng-io/nora/commit/8e33c98140ce8a8ff5ee90b89681e1849dcfc536))
* **tools:** one source for the memory surface, culture reads its own room ([2739833](https://github.com/mikeng-io/nora/commit/27398336d82aae4172b3d580f6b957c7377ded49))


### Security

* **app:** a room's events reach a member only past the chat path's lineage and surprise checks ([17d82f3](https://github.com/mikeng-io/nora/commit/17d82f339bfd28c8ddd868b2d93acfa604cf9b50))


### Changes

* **memory:** memory_search says a span of time is record_query's, and who mentioned something accepts either read on the graph ([ebd0a64](https://github.com/mikeng-io/nora/commit/ebd0a642c8ead38d6ba0990a67c153bcfe5479da))
* **memory:** memory_search sends a read with no topic to record_query, not a topic searched within a span ([4ea626c](https://github.com/mikeng-io/nora/commit/4ea626c44bcf9c768d4d66fe676e6d681ad1b948))
* **memory:** the memory-graph surface holds no Honcho tool, and memory_search's budget is 8 ([1d97e54](https://github.com/mikeng-io/nora/commit/1d97e5402d5761d03c3dce7f2c6c838d5258d757))
* **persona:** renumber settled_at migration to 0120, behind 0118_place_area and 0119_social_item_count ([e5c0ea2](https://github.com/mikeng-io/nora/commit/e5c0ea28517923ca75d7dfe096822e1bee526c25))
* **persona:** reparent 0120_persona_settled_at onto 0118_place_area, one alembic head ([5b6089f](https://github.com/mikeng-io/nora/commit/5b6089f53706f9e8d7dbc375b1cbff73491eff23))
* **persona:** reparent 0120_persona_settled_at onto 0119_social_item_count ([c02dfcd](https://github.com/mikeng-io/nora/commit/c02dfcd1fba992ff7ed38864e74dcd84b46e1167))


### Doctrine

* **conduct:** a plan made for now is a placeholder the real one settles ([34a53ff](https://github.com/mikeng-io/nora/commit/34a53ffcf69d75661aa4bad98efb0c68263a9312))
* **conduct:** the placeholder line names provisional, not the bare 「先」, and keeps a leftover that costs ([b8a907c](https://github.com/mikeng-io/nora/commit/b8a907cae7449827d54d5725b78d2567dd8ec7e8))
* **memory:** memory wording reads true on both memory surfaces ([6eb8a44](https://github.com/mikeng-io/nora/commit/6eb8a448ac01b5d283154d37134fbda309e4e94f))
* **memory:** the speaker-fact rule is a condition, and a failed write still says so ([2922ab2](https://github.com/mikeng-io/nora/commit/2922ab2e5e76451abaa4f95673d4f72c85cc7a1d))

## [6.0.0](https://github.com/mikeng-io/nora/compare/v2.0.0...v6.0.0) (2026-10-15)


### ⚠ BREAKING CHANGES

* **release:** the [version] section is no longer accepted in config.toml; remove it from the live config before deploying this image.

### Features

* **app:** add public privacy and terms pages for Google's consent screen ([2ab589d](https://github.com/mikeng-io/nora/commit/2ab589dbf171af25a6e2d0337a01a3130aa5edf0))
* **app:** make the privacy policy and terms cover Nora as a whole ([4d02988](https://github.com/mikeng-io/nora/commit/4d02988a8d1cee27b8b8f0eec630045253fb6a9a))
* **artifacts:** links open files in the portal behind sign-in, listed under Artifacts ([7ba07bd](https://github.com/mikeng-io/nora/commit/7ba07bd2bb536a6689da2e8bd7707690fc2c7d5a))
* **computer:** computer_browse, a whole browser task done by a sub-agent in the room's browser ([b9c4371](https://github.com/mikeng-io/nora/commit/b9c43718f8756e9bdf6824102102e849795f2c6a))
* **computer:** let any file but a web page leave the computer ([a4b2bba](https://github.com/mikeng-io/nora/commit/a4b2bba329999310b5c29df5d726ffc51f26289b))
* **evals:** a lessons counterfactual tier and corpus to measure the &lt;lessons&gt; block ([167ea14](https://github.com/mikeng-io/nora/commit/167ea14961f093975c9267879840c4ba0105ae9b))
* **evals:** add the retrieval bake-off's harness, adapters and decision rule ([b8e3715](https://github.com/mikeng-io/nora/commit/b8e3715e6c726e6ceba46125bb49aea5ab44cfe4))
* **evals:** add the text-to-image pool and queries for the retrieval bake-off ([16aa1ab](https://github.com/mikeng-io/nora/commit/16aa1ab313b8036a58b400a46a96c811d3458775))
* **evals:** pick among passing arms by the fewest total misses (operator ruling 2026-10-16) ([63e8d83](https://github.com/mikeng-io/nora/commit/63e8d83a796909874b1ec32902fffe01772d47ee))
* **evals:** run bake-off stage 2 through the HF adapter at full precision ([eef4775](https://github.com/mikeng-io/nora/commit/eef47756deca9fdfbb6b704e10dcf4694ac59d92))
* **evals:** run Qwen3-VL-Embedding-2B and jina-embeddings-v5-omni-small in their official formats ([fb582e9](https://github.com/mikeng-io/nora/commit/fb582e9030551bbee19fa43723919ecc84e174e1))
* **evals:** run the bake-off on all three slices, with EmbeddingGemma 2 as stage 2 ([2ca42b8](https://github.com/mikeng-io/nora/commit/2ca42b84d35ac3c5c4d3483d089834d82f9b51cc))
* **evals:** run the recall journeys on a full restore, judged on what she remembers ([724a801](https://github.com/mikeng-io/nora/commit/724a801c0de17b79d011dde43ca94a18c7e24950))
* **external-files:** computer_import copies a linked file into her computer ([5677e6c](https://github.com/mikeng-io/nora/commit/5677e6c40880eba89d29904ee2f261a522b16fb1))
* **external-files:** copy a linked file into her computer with file_fetch(to="computer") ([c11ad91](https://github.com/mikeng-io/nora/commit/c11ad9174cbe05ef7bbd5548eeda5a62be3a5447))
* **external-files:** open a shared file link with file_fetch, by its handle's code or the link ([6478f1d](https://github.com/mikeng-io/nora/commit/6478f1dfe9cd1912969572e4f2b3766583793b48))
* **external-files:** read a shared Google Drive file as text, read-only and never cached ([09cb2b5](https://github.com/mikeng-io/nora/commit/09cb2b5ebb4c752b02dbe9f1d24cbf2b60693e83))
* **external-files:** record shared file links as link handles (S1) ([6182341](https://github.com/mikeng-io/nora/commit/6182341df62163ff825be3b851987bfd4b067d31))
* **fire:** the proactive act turn reasons at its own effort, low by default ([d10bd3e](https://github.com/mikeng-io/nora/commit/d10bd3ea4dbba348f993187a4dd4d3cca93e1288))
* **image-gen:** add OpenAI gpt-image-2 through the Codex subscription lane ([59a0b6a](https://github.com/mikeng-io/nora/commit/59a0b6afe2f55b60803a7ff7671fa9c3b87acde7))
* **lessons:** a direct correction wakes the lesson session within ten minutes ([814fd50](https://github.com/mikeng-io/nora/commit/814fd50903b073a57038b32f1ce20c8a98b9a91a))
* **lessons:** a Lessons session per unit writes lessons from closed response episodes ([e0a2b58](https://github.com/mikeng-io/nora/commit/e0a2b588c2020eef54b02a6087304c700d0be832))
* **lessons:** read every lesson against the law before it is written, and keep refusals as tension rows ([10c772e](https://github.com/mikeng-io/nora/commit/10c772ebb2ebc48606050ecc1c540bfa51eaa8d9))
* **lessons:** render a unit's lessons as a block after &lt;self&gt;, behind a flag that ships off ([3b210a2](https://github.com/mikeng-io/nora/commit/3b210a215c794e897709e614a04b43199e3cfefd))
* **lessons:** the lesson store, its write verbs behind five checks, and an operator rollback CLI (L1, DEC-293) ([f077092](https://github.com/mikeng-io/nora/commit/f07709293769052f3b5c2bc18e5bb9676fbbdee4))
* **media:** media_fetch looks at a shared file's picture or video through the source ([33c0123](https://github.com/mikeng-io/nora/commit/33c0123167a2e9351af978b51fa94ed40c6e854e))
* **media:** media_fetch looks at a shared file's picture or video through the source ([4915fb6](https://github.com/mikeng-io/nora/commit/4915fb648854f3e4c13d000e7d6f7bd72b2da935))
* **memory:** project every Record message and attachment into a memory index (S1) ([49fb13a](https://github.com/mikeng-io/nora/commit/49fb13a55266f2c5d1507fc3fe621212e510f02c))
* **memory:** project notes, memos, lessons, events and accounts into the memory index (S2) ([1a9cea4](https://github.com/mikeng-io/nora/commit/1a9cea48e6e0850330185090408b97e9a4dfafcd))
* **memory:** project the current Rollup build's outings, stays and trips (S3) ([399ed84](https://github.com/mikeng-io/nora/commit/399ed847fa250ac73715760dd502b7172539483f))
* **memory:** rebuild the memory index from the stores, identical to live projection (S4) ([d0962b1](https://github.com/mikeng-io/nora/commit/d0962b15aedfa79ebf6fee912b06d3f9a3e391d9))
* **memory:** search the memory index within the reading room's scope, behind a flag (S5, DEC-313) ([b334a6d](https://github.com/mikeng-io/nora/commit/b334a6d5ccf465d9c90e3584f58b5a2ca16cc66b))
* **memos:** keep what a unit settled as a memo, written by Cognition and read through &lt;memos&gt; and memo_read ([50eda51](https://github.com/mikeng-io/nora/commit/50eda5151a1f7024e0b9f7c73fac8da60cb06d4e))
* **prefill:** tell her when a turn is spoken; context-plan step 3 ruled down under deferral ([8d4b327](https://github.com/mikeng-io/nora/commit/8d4b327e67fe4de5bae58755e31e7c1438c30cdf))
* **prefill:** tell Nora when the turn she is answering was spoken ([11fdd53](https://github.com/mikeng-io/nora/commit/11fdd53191d3cef3acdd3860903e1786e47e0c9f))
* **release:** cut releases with release-please on GitHub and retire the upgrade note ([bddf13d](https://github.com/mikeng-io/nora/commit/bddf13d058a0653bc3163f9bb71c9c90a4f9f64e))
* **rollup:** count an unquoted member message as answering her send ([f93a646](https://github.com/mikeng-io/nora/commit/f93a646393eca38bae3612b973d1c8e196390224))
* **self:** render her own account as a self block first in every prompt and retire self_card ([d96199b](https://github.com/mikeng-io/nora/commit/d96199b2e4f674dad3bbd8aa58693ddb11e5f1bb))
* **tools:** let a tag turn read the Rollup's outings (DEC-312) ([dba4f48](https://github.com/mikeng-io/nora/commit/dba4f48a0cddeeb3e4a5e20a99f6f8efb79da5b6))
* **video:** keep each finished clip and send it as a video ([15b0c68](https://github.com/mikeng-io/nora/commit/15b0c68f286cf2d468344c531bc0f35c32b25d08))
* **video:** Nora starts a short video clip and the poller delivers it as a link ([49aa540](https://github.com/mikeng-io/nora/commit/49aa540a1e092658b6003373f99d2e468845dae6))
* **video:** open a clip on the requester's photo with first_frame ([bc0de51](https://github.com/mikeng-io/nora/commit/bc0de51c0df22ab4dc61d8c8999de9c7114c5081))
* **video:** take a clip or a voice note as a video reference ([67238e4](https://github.com/mikeng-io/nora/commit/67238e4770099511c3a778ba9b6c828b53542547))


### Bug Fixes

* **agent:** a heads-up's answer is still owed, so recovery and the fallback still run ([4499369](https://github.com/mikeng-io/nora/commit/44993693424bee4e6ef0205ab450091a0a3296f2))
* **agent:** more covers any work after the reply, and the guard reads it as the tool does (DEC-294) ([47475fe](https://github.com/mikeng-io/nora/commit/47475fe2329ff82a9b1a6b22c9e967f9f000f1be))
* **app:** declare Discord's issuer so Discord sign-in works again ([8242823](https://github.com/mikeng-io/nora/commit/8242823a356f0a3b06428528bbb28b86535b9416))
* **app:** say truthfully where file text is kept ([4d495b6](https://github.com/mikeng-io/nora/commit/4d495b6b06a29cd5cc83e3c5625999916c8a4d62))
* **artifacts:** answer byte ranges so video plays on iPhone, cap the name ([106dc7b](https://github.com/mikeng-io/nora/commit/106dc7b2752c185b7adfc6f05d4519f05c8333b1))
* **character:** a listed person who never posted is not rescanned from the start every tick ([5f83a2d](https://github.com/mikeng-io/nora/commit/5f83a2d1d911c100661f072d748e22145d8ccbbb))
* **character:** a person session carries no web tools ([ed380f3](https://github.com/mikeng-io/nora/commit/ed380f38f76a678d8d8be6c83c133020183834e3))
* **character:** a person session reads its wake batch, not a room's batch limit ([69ca779](https://github.com/mikeng-io/nora/commit/69ca779fdc9cee5747093234ff17588e27be8325))
* **character:** an episode answered only by follows is not evidence for Nora ([ee03f9f](https://github.com/mikeng-io/nora/commit/ee03f9f497aecc7efcc86ec1d334efbed22459a4))
* **character:** bound the rendered block, overlap the tag read, review fixes ([ade1aaa](https://github.com/mikeng-io/nora/commit/ade1aaaf2df6294917e294bb449982d3979838b3))
* **character:** hand no uncited room account to a person or unit session ([549bcd5](https://github.com/mikeng-io/nora/commit/549bcd54cd34623c8cc8ce2db12d9799581c6268))
* **character:** Nora wakes on evidence episodes and cites at least three ([e80c145](https://github.com/mikeng-io/nora/commit/e80c145e871d0b569f47da93a5b80fa05fa70569))
* **character:** render accounts for the people in the turn, capped ([2372986](https://github.com/mikeng-io/nora/commit/2372986922e13495ae7901928472c407c8e55feb))
* **character:** stop the input blocks telling a session to continue the old account ([0d06fb1](https://github.com/mikeng-io/nora/commit/0d06fb18ccdf167e8cac8bd04f93b5dc4c811065))
* **character:** the episode ban is on the text, citations still list them ([3cdb5a6](https://github.com/mikeng-io/nora/commit/3cdb5a6fd3d825efa18d60dce8cc3d7dc92a682a))
* **computer:** keep non-UTF-8 pages in and UTF-16 text out of audio ([957fb0b](https://github.com/mikeng-io/nora/commit/957fb0b967702ffb2f5b5bc1a5a79507411929f6))
* **computer:** the browse client runs off the page's world, waits by loaderId, and asks once ([862ab24](https://github.com/mikeng-io/nora/commit/862ab24527684833bc8f38504482c4a0052fc685))
* **culture:** never hand an uncited previous account to the room pass ([fbf5f55](https://github.com/mikeng-io/nora/commit/fbf5f559fa87911b7cf3b65974a0f4d360fe35cc))
* **deploy:** fail before ssh when LOCK is unset ([36805d3](https://github.com/mikeng-io/nora/commit/36805d33ef3b522d400d139b8bc70c65f12817e3))
* **deploy:** hand the nora container PULSE_API_BASE ([f82a4d6](https://github.com/mikeng-io/nora/commit/f82a4d67d87e644c90f13e939598e729ef227646))
* **deploy:** hold the deploy lock with flock -o so nothing a deploy starts inherits it ([d64a41c](https://github.com/mikeng-io/nora/commit/d64a41cb6356f44aab35a6cbe2ea7d0a60d4175a))
* **deploy:** read the Signal account and the Pulse base from .env, not a scrubbed literal ([7613c03](https://github.com/mikeng-io/nora/commit/7613c033c076dc5663cbda9c016cf2e188c2cab4))
* **doctrine:** a classified part carries a content hash, and the ambiguous three are law (DEC-291) ([6227c24](https://github.com/mikeng-io/nora/commit/6227c24a29c48fcbb08d76317ba6994770a2caa4))
* **doctrine:** act on the Codex and Kimi review of the acting and hand-off lines ([6f5d88e](https://github.com/mikeng-io/nora/commit/6f5d88e77040424ea5d7a2be1970b3878b49f308))
* **doctrine:** ground the location law in the tools, restore voice and DEC-90 text, de-orphan moved lines ([70dfaf0](https://github.com/mikeng-io/nora/commit/70dfaf0d579fa887544795549a82a6133b150960))
* **dreamer:** an unsettled Character session logs a warning, not a stack trace ([764cfac](https://github.com/mikeng-io/nora/commit/764cfacc1cbc8436a9c98f663f0bd43bc646e696))
* **dreamer:** mark a unit that raised as error on its trace root ([fe07854](https://github.com/mikeng-io/nora/commit/fe07854304be5e3f63d8d32c7022bb48ca84e471))
* **engagement:** log after_heads_up from the guard, not from delivered ([82bbd3c](https://github.com/mikeng-io/nora/commit/82bbd3c405f807eb74da15dab28a358749ec2710))
* **engagement:** the tag turn's clock line reads the injected clock ([def0c33](https://github.com/mikeng-io/nora/commit/def0c33bd9b7044f6d6fc981b9669bc19723cfd6))
* **eval:** a snapshot copies the unit's and the listed persons' accounts ([cca0629](https://github.com/mikeng-io/nora/commit/cca062983389a12f232ce9791e0bade8c0885f69))
* **evals:** a proactive case row replaces a seeded copy that names no note ([ce83614](https://github.com/mikeng-io/nora/commit/ce836145b49e1f222bfc39a2f8ec99ff9300dfc3))
* **evals:** a sandbox Signal send lands instead of answering refused ([921756d](https://github.com/mikeng-io/nora/commit/921756dac2019483c3bbe2b08fbfdd7b0c83c33b))
* **evals:** a text must_cite grades the message, not a silence the case allows ([0a61144](https://github.com/mikeng-io/nora/commit/0a61144c2689470dd984a6c357d9977e3942e5bf))
* **evals:** check what llama-server would embed for WeMM, and run it at fp32 through HF ([3a4a3fc](https://github.com/mikeng-io/nora/commit/3a4a3fc1143dacd1060c90904d604f45f338ee87))
* **evals:** check what the HF adapter loaded, and stop the watchdog on low free swap ([cab3325](https://github.com/mikeng-io/nora/commit/cab33251fc5e2ce6556aa952480b765b289a023f))
* **evals:** close the bake-off's fail-open paths and adopt the halve-the-misses rule ([60a9405](https://github.com/mikeng-io/nora/commit/60a940523a5b074574662d1d942af89c4b8b133f))
* **evals:** either counts a turn that decided on silence as an answer ([a78a899](https://github.com/mikeng-io/nora/commit/a78a8991fa727bf1291c91b1ed8f50071073288c))
* **evals:** feed WeMM-2B its own input format through llama-server ([0b9c3bd](https://github.com/mikeng-io/nora/commit/0b9c3bda3e5f900e5b46e7479ac73342d8368071))
* **evals:** give Qwen3-VL-Embedding queries the vendor's retrieval instruction, and test the loader ([4dfe55a](https://github.com/mikeng-io/nora/commit/4dfe55aeb9d8730635d5f0f246dd0d1d2ac87bd3))
* **evals:** load each bake-off slice from the files set.yaml names for it ([fdff384](https://github.com/mikeng-io/nora/commit/fdff384fe1d2d6522759191c3ced0650350d1163))
* **evals:** make the recall corpus judge-only and pin its evidence wiring, per review ([81b891d](https://github.com/mikeng-io/nora/commit/81b891d358693b8ac7fba0278a0ff4f8c6dac4e4))
* **evals:** match WeMM's tokenizer on every added token, and re-derive both verdicts from the files ([d7ae7c2](https://github.com/mikeng-io/nora/commit/d7ae7c268cd69843086995eb8bd8d9bd318e963c))
* **evals:** name the blind lessons cases and refuse seeding over held lessons ([478a948](https://github.com/mikeng-io/nora/commit/478a9482a49b64477fdbb00758822772ed17d543))
* **evals:** never read a self-closed block as an opening tag ([591dd4e](https://github.com/mikeng-io/nora/commit/591dd4ec74937e259f0c9b9570c051461432bb64))
* **evals:** only a turn that ran counts as an either answer, not a screened row ([101552b](https://github.com/mikeng-io/nora/commit/101552ba3df6d95ec37b8721b561fc375bcf28d3))
* **evals:** refuse a candidate arm measured twice, and load the first Qwen run as qwen3vl-defaultinst ([de047b0](https://github.com/mikeng-io/nora/commit/de047b048e0be02959d30b9b6fe04a87c17e9c30))
* **evals:** resolve the scrubbed corpus anchors through a private map on the deploy host ([89b690f](https://github.com/mikeng-io/nora/commit/89b690f71b6d3588d7f4a0b69225f91e944263b7))
* **evals:** rewrite the bake-off's text-to-image queries and labels blind ([1ab2328](https://github.com/mikeng-io/nora/commit/1ab232874573bd7612934f5169b01c5f7445ad9d))
* **evals:** seed entity-anchored notes, and let a case row replace its seeded copy ([28894a5](https://github.com/mikeng-io/nora/commit/28894a513ebbfe20003b2da53dbdc9e0021baae3))
* **evals:** settle waits on the tasks a turn spawned, not on a count ([b34d34e](https://github.com/mikeng-io/nora/commit/b34d34e15916d3ea8e5ac380ffc1dee7e14ce0a1))
* **evals:** show the recall judge every context block her turn was shown ([ba17dcd](https://github.com/mikeng-io/nora/commit/ba17dcdd98f5629cb979eaf6ec9e48a3085c626c))
* **evals:** translate names glued to Cantonese, withhold the real room in a refusal ([936766e](https://github.com/mikeng-io/nora/commit/936766efe76fafe236bf221bfcc2d76366b81344))
* **evals:** write an array setting as an array in the eval subject config ([6e37873](https://github.com/mikeng-io/nora/commit/6e378732f1ac8d160a96e2db0a1fc8693b1558f4))
* **external-files:** a link she builds around a handle's code is that code ([25a48a8](https://github.com/mikeng-io/nora/commit/25a48a82809212e35060141b2fe746acc88cf3ce))
* **external-files:** a link she builds around a handle's code is that code ([c6c0b25](https://github.com/mikeng-io/nora/commit/c6c0b25ee5076301d058737a4a17d4871c0311bc))
* **external-files:** close the raw-link paths the PR 795 review found ([08849b6](https://github.com/mikeng-io/nora/commit/08849b62a16524b83a1dc84a4c2f64b54105040a))
* **external-files:** keep a trailing id underscore, unwrap nested links, split glued ones ([cc1fdbc](https://github.com/mikeng-io/nora/commit/cc1fdbc2b07dbf8300f8d8a37d38e246bb34e815))
* **external-files:** keep the raw code out of computer_import's audit row ([915bf76](https://github.com/mikeng-io/nora/commit/915bf7614b1e52637cabdf120db72f41977ce066))
* **external-files:** parse in a killable child, stream OOXML once, refuse bzip2/LZMA members ([0a66209](https://github.com/mikeng-io/nora/commit/0a66209496ec2e967f47a8e2842d5346c24139b3))
* **external-files:** read a made-up link's code only from its id slot, one argument at a time ([3e5ecab](https://github.com/mikeng-io/nora/commit/3e5ecabcafb210e876690ab2a121063855cadd19))
* **external-files:** read-only in the credential, row lines charged, OOM is too_large ([e23b3e1](https://github.com/mikeng-io/nora/commit/e23b3e1b38aa02521bde3a73437356b78c00953a))
* **external-files:** refuse a compressed body cut off mid-stream ([79cb347](https://github.com/mikeng-io/nora/commit/79cb347892787c39b2d2abca078b0e9eba48e154))
* **file-fetch:** clamp the name, render links in the text, claim file links only when wired ([2531981](https://github.com/mikeng-io/nora/commit/25319812fde8247bb2ba8cadf7829e0a99bb7aa1))
* **fire:** carry the room's location trust into a fire turn's where_is ([e7b61ed](https://github.com/mikeng-io/nora/commit/e7b61edefdec7846b9df895d5aecd95f567e6aeb))
* **fire:** keep a shadow-held participation turn strict, and correct the comments ([52cef62](https://github.com/mikeng-io/nora/commit/52cef62ee0d63f3c139ce6a1906686be4c3ce092))
* **fire:** the proactive turn has its own per-call output ceiling ([6351968](https://github.com/mikeng-io/nora/commit/6351968a57ad91fdcc62fc126ce45fb7cd026fcf))
* **google:** read a gzipped token answer, and ask for an uncompressed one ([07ca39e](https://github.com/mikeng-io/nora/commit/07ca39e1e43ca29d0129abce471de01f8cce0fbe))
* **guards:** refuse a reply that carries the prompt's transcript markup ([7e17859](https://github.com/mikeng-io/nora/commit/7e17859ca9b58ef9199fc511e8688401cbed8c4c))
* **guards:** refuse a reply that carries the prompt's transcript markup ([a7fb65f](https://github.com/mikeng-io/nora/commit/a7fb65ffa9d393b349609924889b60ff0fd8c8cf))
* **hooks:** blank project identity before denylist matching ([0ad69e0](https://github.com/mikeng-io/nora/commit/0ad69e07d9480c0fb1814e687673f02d65cc6e60))
* **hooks:** never blank the bare stem or another mailbox at the domain ([a1fd287](https://github.com/mikeng-io/nora/commit/a1fd2876d0f50340ade31fb923a90461a578763c))
* **image_gen:** adopt a pre-fingerprint state file, falling back to the login ([3db23e7](https://github.com/mikeng-io/nora/commit/3db23e73baaa1a168fa3de4e59d12eb93d6d0c16))
* **image_gen:** close the keepalive review's findings ([93ea159](https://github.com/mikeng-io/nora/commit/93ea159a90fb8c911fcfd15ef6263770d921ab4f))
* **image_gen:** keep both OAuth logins alive on a schedule, and loud ([2c5ed19](https://github.com/mikeng-io/nora/commit/2c5ed1927a3dd0b29db67d6e7f41e6373ff19da3))
* **image-gen:** count a repeated reference once and refuse an empty one ([c771cf8](https://github.com/mikeng-io/nora/commit/c771cf86b3895f10c237afcb47a0ee179b0f7c34))
* **image-gen:** keep the Codex lane's rotated token through failed writes and cancellation ([ae6d1f5](https://github.com/mikeng-io/nora/commit/ae6d1f5538c83b011a1b355c9a5be99064cd841c))
* **lessons:** a head that moved is a conflict, the operator can floor a session-retired lesson, and a lesson needs 12 letters ([#756](https://github.com/mikeng-io/nora/issues/756) review) ([6de9bec](https://github.com/mikeng-io/nora/commit/6de9bec2b773a104f53be437d4896a4be6872a08))
* **lessons:** count an @-mention as addressing her, read a curly don't, and name her only as a word ([c669558](https://github.com/mikeng-io/nora/commit/c669558116e4445be4f97e4c5755048e2c5b008d))
* **lessons:** escape the lesson into the judge, read doubt as conflict, and use the raw JSON client ([1aaf98a](https://github.com/mikeng-io/nora/commit/1aaf98abf47853f9c92ce369c0309a29c9ce6865))
* **lessons:** name a held lesson by handle in refusals, and hold back a batch too short to cite ([290d348](https://github.com/mikeng-io/nora/commit/290d348ea65fe67c476a9c272e922747f2934cfb))
* **lessons:** seed eval lessons a millisecond apart so their order is stable ([b9f0c17](https://github.com/mikeng-io/nora/commit/b9f0c17773e3b9117c282da44125bf78c8e2c453))
* **links:** treat a percent-decoded Maps URL as present, name the blob store ([8763841](https://github.com/mikeng-io/nora/commit/87638418bd02f124260cad6d891a36761a06d79d))
* **media:** close the review's gaps in media_fetch's shared-file path ([0fd7ab6](https://github.com/mikeng-io/nora/commit/0fd7ab65fd99cb0b37d48632e49a3435d692e5d2))
* **memory:** hold a hub while attaching to it, and drop edgeless hubs on every path ([d20fe4f](https://github.com/mikeng-io/nora/commit/d20fe4f5219e355225c9740a0d60102c1dcc7cbb))
* **memory:** index a person account only under a proven unit, and lock the event on RSVP ([aef5f27](https://github.com/mikeng-io/nora/commit/aef5f27459989071ab1c49461f28e3fe7c9d0484))
* **memory:** keep a queued episode through a concurrent build switch, and drain fairly ([e2104df](https://github.com/mikeng-io/nora/commit/e2104df0dfd1736abfd819bef23bde5021037698))
* **memory:** queue any number of failed ids, clear a queue row on success, tighten the guard ([0759aad](https://github.com/mikeng-io/nora/commit/0759aadcee2ff39d8e9aa92b3db5e4ddc14728d0))
* **memory:** screen identifiers before truncation and keep every search failure fail-closed ([25c779d](https://github.com/mikeng-io/nora/commit/25c779df7e8dd4754c20a89e7500e21b7fff14e1))
* **memos:** bump conduct's version and cover memo_read and the memo tables where the suite enumerates them ([67bb267](https://github.com/mikeng-io/nora/commit/67bb2679c22331f3047be35d4899208ad24c51b5))
* **memos:** make the keep promise true and timeless, keep values out of titles, cap &lt;memos&gt;, and close the review's gaps ([3c7785b](https://github.com/mikeng-io/nora/commit/3c7785b56601de265b012c49e534bbea4d1f7421))
* **notes:** complete a missing or first-name attribution from the cited senders ([6ef83ed](https://github.com/mikeng-io/nora/commit/6ef83edd8e1955d714be7bdd829a8a234327bca8))
* **notes:** complete names only when one person can have said the line ([38a8078](https://github.com/mikeng-io/nora/commit/38a807870028c0ad1cf8e9dd23142bbee555b6a2))
* **prompt:** #n and reply_to index the shown rows, who_said alone gets the deeper read ([6ee0747](https://github.com/mikeng-io/nora/commit/6ee0747b67369b6c4fcf198ae4d8e5add7e23cca))
* **rollup:** a quote of another member's message is not a follow ([88511d1](https://github.com/mikeng-io/nora/commit/88511d1d8ba8d5b532cda6e0c2cbc281542b5d1c))
* **scrub:** the ordinary word stays when a member's surname is also that word ([a532d48](https://github.com/mikeng-io/nora/commit/a532d4843cd02022876bd721e97614e3cf4a4360))
* **self:** cap the self block on characters and keep a location room's sends out of her account ([7d7ecf9](https://github.com/mikeng-io/nora/commit/7d7ecf983b8183282c6cbd68ca60c2cb00b6f3a5))
* **self:** render her unit-wide account only in rooms that may hold it (R-31) ([44108ce](https://github.com/mikeng-io/nora/commit/44108ce00cf8b24c26c104ec5e43a2a199473d15))
* **skills:** keep the video prompt rules inside what the tool can do ([3b045a7](https://github.com/mikeng-io/nora/commit/3b045a7a90cdc9a89634402eb95fc719ddc8fcfc))
* **skills:** tell Nora her computer reaches the public web, not nothing ([1ea4cf1](https://github.com/mikeng-io/nora/commit/1ea4cf16443233112d692093120219aec6b4c4c5))
* **skills:** write video prompts the way MiniMax H3 reads them ([434b407](https://github.com/mikeng-io/nora/commit/434b407c7592d82e22626236a2b027bd1c0d16e4))
* **snapshot:** restore the backfill a migration dropped, so a full-restore case runs ([f13fe20](https://github.com/mikeng-io/nora/commit/f13fe20fe5345e2b080800874d6e3145150e1e97))
* **social:** name Nora's OpenCLI profile on every read, never the default ([ce3b277](https://github.com/mikeng-io/nora/commit/ce3b2778672b79bd935cf362469346c1aa6ffc02))
* **social:** refuse a blank OpenCLI profile in the probe too, and document it ([e729404](https://github.com/mikeng-io/nora/commit/e729404f613f792af6b72eb3b6aabae5a3c4a2de))
* **tools:** media_fetch points a file link handle at file_fetch too ([3ec2b8e](https://github.com/mikeng-io/nora/commit/3ec2b8e8e71f528d0726c755223796ad67fcdb5b))
* **tools:** the now tool reads the turn's injected clock, as the clock line does ([148dae1](https://github.com/mikeng-io/nora/commit/148dae11364d878ce78745d1e48cca7ddf966e82))
* **tools:** web_fetch points a file link handle at file_fetch ([72f383f](https://github.com/mikeng-io/nora/commit/72f383f14d460617212287334f9167e68507c78a))
* **tools:** web_fetch points a file link handle at file_fetch ([97a46de](https://github.com/mikeng-io/nora/commit/97a46de5c02024f266ad63cef95f4dc8be961fde))
* **video:** answer a room at its cap before encoding its references ([be1256e](https://github.com/mikeng-io/nora/commit/be1256eabff2e0ad1ee4a1508f9bb192d82b4bc2))
* **video:** keep a 2 s share at the floor and read a WebM picture length ([336406f](https://github.com/mikeng-io/nora/commit/336406f474722eaac9d18d751f3bc87929b4f031))
* **video:** keep a clip silent unless audio may leave, and fit inside every limit ([de2147e](https://github.com/mikeng-io/nora/commit/de2147ee75a91a47235b0efe9436f5cf1e9c5f27))
* **video:** let the words-only call run after a refused reference ([3354b5c](https://github.com/mikeng-io/nora/commit/3354b5c4e5abf521b14de45e9f590e6be40fa595))
* **video:** treat an accepted create with no task id as uncertain ([7ca9537](https://github.com/mikeng-io/nora/commit/7ca95377b99118cecca3ae432c1721d7e09c83a8))


### Security

* **culture:** the room fold no longer reads the room's standing, so no presence line reaches unit-wide accounts ([67482d0](https://github.com/mikeng-io/nora/commit/67482d0ee61cbc2d062f536e6b9992ecf3f74ecd))
* **external-files:** bound every read of a shared file while it is read, not after ([47e6cb0](https://github.com/mikeng-io/nora/commit/47e6cb049c4009b321f50c2ed3745d88d00a74d0))
* **hooks:** the identifier hooks decide by rule, never by a model ([6b11c3b](https://github.com/mikeng-io/nora/commit/6b11c3b1d2c6a64fa17cabcff773eb56fe7becd7))
* **scrub:** move test coordinates that sat on real dwell places ([13c8999](https://github.com/mikeng-io/nora/commit/13c8999052c63fc61e061ccef17e82a458b05e1d))
* **scrub:** replace real identifiers that came back after the clean-forward ([a4f6a3e](https://github.com/mikeng-io/nora/commit/a4f6a3e55f1dae980614b50742d9b5083fc3dc2e))
* **scrub:** replace the street names that sat beside person-linked coordinates ([3b08d84](https://github.com/mikeng-io/nora/commit/3b08d8418cf890e269bf96f6c7e718d719615646))
* **scrub:** the tree carries no real identifier, fixed forward before the history rewrite ([27cacae](https://github.com/mikeng-io/nora/commit/27cacaed6b6d43ed3440fb673e5e91aebef9ad17))


### Changes

* **agent:** a heads-up is her own flag on send_reply, not inferred from more ([7645ff3](https://github.com/mikeng-io/nora/commit/7645ff30e36cd1fe3b106af7b85e76eaa9af7576))
* **agent:** a send_reply ends the turn unless it carries more=true (DEC-293) ([6311580](https://github.com/mikeng-io/nora/commit/6311580b2a83a96f2a8d9f7ca31fa83dc459799d))
* **character:** Nora writes her own account without retelling single episodes ([c61088d](https://github.com/mikeng-io/nora/commit/c61088d87398b55b1db2d9945bc81ea35061f8f9))
* **character:** write accounts as short syntheses of a few traits, re-judged each time ([7adfd72](https://github.com/mikeng-io/nora/commit/7adfd725958dad1ae0fe4b5d4c1ce4245d34724b))
* **dreamer:** open each unit as its own trace, the pass as its session ([7e30024](https://github.com/mikeng-io/nora/commit/7e30024d511210a1f5409d67b8ddb47c5cabd10f))
* **events:** an event owns no reminder; the daily floors bring Nora the coming ones ([888beb1](https://github.com/mikeng-io/nora/commit/888beb12010ca7722791b5f3154c8caae04fa8cb))
* **image-gen:** follow the active provider's reference image limit ([770f769](https://github.com/mikeng-io/nora/commit/770f769f638c8b830dde8d4f8e4f2e7141d955a5))
* **lessons:** a lesson goes ahead of the doctrine's practice, never its law (DEC-311) ([aebe442](https://github.com/mikeng-io/nora/commit/aebe442758400cb95bab48e096fb9ee73a051dfc))
* **lessons:** a lesson goes ahead of the doctrine's practice, never its law (DEC-311) ([1f6c575](https://github.com/mikeng-io/nora/commit/1f6c5754c5207d3f171aaab59cf0c8015bfe0678))
* **participation:** drop the silence base rate from the participation header ([0382555](https://github.com/mikeng-io/nora/commit/0382555fc68d89f16373ebb7ca3ff3c8f6253a89))
* **prompt:** show the tag turn 20 transcript rows, keep the 40-row read for lookups ([c9d0e05](https://github.com/mikeng-io/nora/commit/c9d0e05c96820b72fad818bd20504a617205c24d))
* **self:** drop the location-off-only evidence filter on her account ([27a0315](https://github.com/mikeng-io/nora/commit/27a03159ef2764616fc712ab8a76d9237265b874))
* **video:** count the video_create daily cap per room, rename the key ([1915aab](https://github.com/mikeng-io/nora/commit/1915aab719855e88077a6a38aae6abd5db293894))


### Doctrine

* **classification:** rule the sort's eleven AMBIGUOUS rows and add an identity seed (DEC-309) ([a11c348](https://github.com/mikeng-io/nora/commit/a11c348e1bf792c06802e1bcc55b64c84b527aef))
* **conduct:** say what you are doing first when the work will keep the room waiting ([0c2c760](https://github.com/mikeng-io/nora/commit/0c2c760a444233255da767ded0db8e1bacc977bd))
* **conduct:** take back the line moved from silence.md (v41) ([8a7d519](https://github.com/mikeng-io/nora/commit/8a7d5195f36c8e0cf1a9e29738a5334027858cc4))
* dissolve silence.md into the turn headers and conduct ([06d2d24](https://github.com/mikeng-io/nora/commit/06d2d24ea8c332ac7db9fa03118477e3d7be2c8f))
* dissolve silence.md into the turn headers and conduct ([1bffd20](https://github.com/mikeng-io/nora/commit/1bffd20333002f48c98c29dd04785cffd940b00b))
* **identity:** say a work place is not the closed machine, that she acts, and when to hand work off ([54c8d4e](https://github.com/mikeng-io/nora/commit/54c8d4e6ccecbc8fcd2665bef6acca1291e27be3))
* **seed:** voice, belonging and conduct character is seed, not grown ([9c09fe6](https://github.com/mikeng-io/nora/commit/9c09fe612829e9af7c62fc69f5b1a7c716d106a9))
* **seed:** voice, belonging and conduct character is seed, not grown ([0ca09b0](https://github.com/mikeng-io/nora/commit/0ca09b0f8d36a6309587601cb3c0c14f04bd49d7))
* sort every rule into law, practice or character with no text change (DEC-291) ([bbab6c9](https://github.com/mikeng-io/nora/commit/bbab6c99afdf2ab687634b9d169c5cb5eb794908))
* **sort:** mark the identity seed as its own bucket, never cut ([fda9cb3](https://github.com/mikeng-io/nora/commit/fda9cb3966b7de72bf4a9b5273a43db762789045))
* **summons:** the turn states its reply limit; the number leaves public/conduct.md ([bd1275d](https://github.com/mikeng-io/nora/commit/bd1275d5e76f9424c4e5887c6da49f8342f0d9ee))
* **summons:** the turn states its reply limit; the number leaves public/conduct.md ([4894624](https://github.com/mikeng-io/nora/commit/4894624ffa867237bfcb1a85c34ebf81e9f16b6d))
