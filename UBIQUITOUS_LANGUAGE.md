# Ubiquitous Language

These terms mean the same thing in the interface, the documentation and the implementation.

| Term | Meaning |
| --- | --- |
| **Buzz Server** | The standalone product for running and managing Buzz Agents on a headless Linux host. Not a Buzz relay. |
| **Server-CLI** | The complete management interface on the host. It can create, list, start, stop, configure and delete agents without a desktop client. |
| **Host** | The Linux machine where the operator runs Buzz Server and its agents. |
| **Desktop Client** | Buzz Desktop, used to address agents through Buzz and, on supported versions, sign ownership proofs. |
| **Operator** | A person authorized to manage agents from a login on the host. Dedicated-account changes require explicit operator sudo. |
| **Run Target** | The environment where an agent runs, such as a local machine or a remote Linux host. |
| **Agent** | The assistant you address in Buzz, with an Agent Identity, a profile, a runtime configuration and, where present, Agent State. **Local** and **Remote** describe where it runs, not two kinds of identity. |
| **Agent Identity** | The stable public Buzz key under which the agent is addressed and answers. Not a display name, not a provider login and not a Linux account. |
| **Agent Profile** | Details visible in Buzz such as display name, avatar and description. Changing the profile does not create a new Agent Identity. |
| **Runtime Configuration** | The agent's operating parameters: the chosen harness, provider and model, the system prompt, and references to credentials. Not the state the agent has built up. |
| **Harness** | The runtime component that runs the agent or connects its execution to Buzz. The Inference Provider supplies model inference; it is neither the harness nor the host. |
| **Agent State** | Durable state the agent has built up: memory, saved sessions and working files. Public Buzz messages, process memory and credentials are separate from it. |
| **Linux Account** | The operating system account an agent runs under. A separate unprivileged **service account** per agent can keep its files and credentials apart from those of other agents. Not the operator's login and not the Agent Identity. |
| **Create Agent** | Create a new agent with its own identity on the chosen Run Target. Not moving an existing agent. |
| **Reconfigure Agent** | Change the configuration or profile of an existing agent, through the Server-CLI. |
| **Adopt Agent** | Bring one standalone `buzz-acp` Agent Identity under management on a dedicated Pi account. Keep its public key, profile and sender access. Start fresh Agent State and keep the original worker available for rollback. |
| **Move Agent** | Shift operation, configuration and durable state to another Run Target while keeping the same Agent Identity. Never a second active agent under that key. |
| **Delete Agent** | Take the managed agent out of operation on the host and remove it from management. Private data and earlier Buzz messages are retained. |

**Managing and addressing are separate.** The operator manages agents through the Server-CLI. Desktop and Mobile address agents through Buzz without an open operator session.

See the [Vision](VISION.md) for the operator workflow.
