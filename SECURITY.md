# Privacy and security

## Before enabling a service

Use an approved project and endpoint. By default, keep the API key in the environment of the client that starts the hooks. Give an installation assistant the **variable name only**. If reusing an existing local profile, protect its directory, verify its HTTPS endpoint and keep both files outside the project and any shared export. Never paste a key into chat, a command, a URL or a project file.

| Operation | Data boundary |
| --- | --- |
| Offline demo and install preview | The demo uses synthetic data on loopback. The preview lists managed files. Neither sends a task to your provider. |
| Live comparison | Authorized task text, selected source content and proposals can be sent for generation and review. File patterns restrict files only. Prompts may themselves contain confidential material. |
| Full-project outcomes | Local session records and working files establish the starting state. The planner can receive a relative file inventory. Selected files may be hidden or ignored by Git. The reviewer can receive both submissions and final answers. It uses the candidate service by default. |
| Optional trace replay | Can include past messages, system instructions and tool output. It is separate from standard trial setup. |
| Voluntary export | A local JSON file contains counters, available token sums, client, route fingerprint, series ID and revision. Successive exports are linkable. A known route may be recognizable. |

A separate review service also needs approval. It can receive the task, paths, starting sources, both answers and check results.

Screening can miss secrets. Pause before confidential work. Requests already in flight may finish. Providers apply their own retention policies.

## Local files

Review project hooks, MCP tools and generated paths before trusting them. Inspect `git status` before committing. Keep profiles, replay inputs, local reports and logs private. Uninstall restores managed files and clears replay inputs. Metrics, reports, client history and previously shared files may remain. See [controls and removal](docs/user-guide.md#data-and-controls).

## Report a concern

Contact the maintainers privately. Include the build, client, OS, Python version and a minimal reproduction with synthetic data. Describe the expected behavior and any unexpected transfer. Omit credentials, personal paths, private code and raw logs. If a credential may have been exposed, revoke it with its issuer and replace it before resuming.
