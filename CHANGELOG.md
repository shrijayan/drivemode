# Changelog

## [0.5.0](https://github.com/shrijayan/handsfri/compare/v0.4.0...v0.5.0) (2026-12-05)


### Features

* follow-ups reach a working task mid-turn, sessions continue in place, no more endless 'still working' ([#10](https://github.com/shrijayan/handsfri/issues/10)) ([4feb38a](https://github.com/shrijayan/handsfri/commit/4feb38a4de847832f8f19c957c40d00597b97fd2))

## [0.4.0](https://github.com/shrijayan/handsfri/compare/v0.3.0...v0.4.0) (2026-12-05)


### Features

* full access by default, so voice tasks run Claude Code in bypass permissions mode ([#8](https://github.com/shrijayan/handsfri/issues/8)) ([441b13b](https://github.com/shrijayan/handsfri/commit/441b13bf7c85eeb46e50c65c909980a1ce58787d))


### Bug Fixes

* a git repository needs its own Claude Code trust before tasks run there as background sessions ([d237455](https://github.com/shrijayan/handsfri/commit/d23745580ca9bae34de0424f8989961d28c4ecb6))
* resuming a session by voice no longer renames it in claude agents ([ee56ad3](https://github.com/shrijayan/handsfri/commit/ee56ad3b3e1183f69a9196b27fbd0777d3ca9080))
* voice assistant keeps waiting for a running task and speaks its result when done ([#9](https://github.com/shrijayan/handsfri/issues/9)) ([2f6f94f](https://github.com/shrijayan/handsfri/commit/2f6f94fef1952af0ed22db1b1edbf4b080557faa))

## [0.3.0](https://github.com/shrijayan/handsfri/compare/v0.2.0...v0.3.0) (2026-11-29)


### Features

* settings menu, update notice to the voice app, connector named Claude Code MCP; fix npx on a fresh machine ([4beec37](https://github.com/shrijayan/handsfri/commit/4beec3732cf74cbfba9d84eb78836f071ba7a248))


### Bug Fixes

* every start_task result tells the voice app to send follow-ups with reply_to_task ([6222898](https://github.com/shrijayan/handsfri/commit/622289895532ca3ca483518c05e39bb77c5a21ae))

## [0.2.0](https://github.com/shrijayan/handsfri/compare/v0.1.0...v0.2.0) (2026-11-29)


### Features

* add a landing page published to GitHub Pages ([6fa81e7](https://github.com/shrijayan/handsfri/commit/6fa81e79316e0e45a613530d30e492009f38d47f))
* automatic updates from GitHub releases, handsfri update and --version ([70bb3a2](https://github.com/shrijayan/handsfri/commit/70bb3a2ba1caa1f9c0460ec5fb6febfe73b39684))
* setup asks Claude or ChatGPT, defaults to ask mode and keeps the saved port ([cd262a1](https://github.com/shrijayan/handsfri/commit/cd262a104e148bc97cfc57c6b932eefb6b55236f))
* setup no longer asks for folders or before taking over Tailscale port 443 ([feb4448](https://github.com/shrijayan/handsfri/commit/feb4448e8126ace3c932a556a3c59c61b5ecac69))
* setup opens claude.ai's Add custom connector with the URL filled in ([380efce](https://github.com/shrijayan/handsfri/commit/380efce8aaa978b63bccf999922316a1aa9c94d4))
* setup starts Handsfri at login without asking (--no-service skips it) ([43d958d](https://github.com/shrijayan/handsfri/commit/43d958d98acc959b9d10f9be667d2c82115d39cb))


### Bug Fixes

* Claude Code sign-in check crashed during curl | sh setup on macOS ([c341f6c](https://github.com/shrijayan/handsfri/commit/c341f6cda2582e7657e114887d93eabb229ac731))
* follow-ups go to the same session, also while the task is still working ([dca0f18](https://github.com/shrijayan/handsfri/commit/dca0f18fb6fe33eb84d099c722d19b674cb0b494))


### Documentation

* shorten the README to install, connect and safety ([0287664](https://github.com/shrijayan/handsfri/commit/02876646bd9e12f5ccad378f8710e1112429e6ce))
