# PatchProof Architecture and ADRs

## 1. Project goal

PatchProof v1 ek CLI tool hoga. Ye GitHub issue fetch karega, target repo samajh kar fix ka AI spec banayega, aur human approval ke baad har task implement aur verify karega. Saare tasks pass hone par PatchProof pull request kholega. PR ka review aur merge human karega.

[AI Agent Engineering Handbook](01-ai-agent-engineering-handbook.md) mein spec-driven development, tool calling aur sandboxing ka background hai.

## 2. Current implementation

| File | Abhi kya karta hai |
| --- | --- |
| [`main.py`](../main.py) | Issue number input leta hai, GitHub API se issue fetch karta hai, aur number, title, body aur state print karta hai |
| [`spec_agent.py`](../spec_agent.py) | Local version LLM ko `spec_agent_instructions.md` deta hai aur example task ka plan print karta hai |
| `executor_agent.py` | Local prototype `executor_agent_instructions.md` ke saath LLM call karta hai aur example prompt ke liye code print karta hai |

Teeno standalone scripts hain. Repo cloning, repo tools, Pydantic schemas, orchestration, verification retries, Docker sandbox aur PR creation planned hain.

## 3. Planned v1 architecture

### Module responsibilities

| Module | Planned responsibility |
| --- | --- |
| `fetch_issue.py` | GitHub issue fetching ko existing `main.py` se move karna aur GitHub PR creation sambhalna |
| `schemas.py` | Pydantic se `Issue`, `PR` aur `Task` data validate karna |
| `tools.py` | Repo search aur editing tools, Git helpers aur `run_tests()` provide karna |
| `spec_agent.py` | Repo read tools use karke task-by-task Markdown spec banana |
| `executor_agent.py` | Ek task ke liye repo edits karna aur verification failures par changes revise karna |
| `main.py` | CLI, approval, agent sessions, task sequencing aur Git workflow coordinate karna |

### Execution lifecycle

```mermaid
flowchart TD
    Start["Fetch issue, clone repo, and create branch"] --> Plan["Analyze repo and draft spec"]
    Plan --> Approval{"Human approves spec?"}
    Approval -->|Request changes| Plan
    Approval -->|Decline| Stop["Stop"]
    Approval -->|Approve| Session["Start a fresh executor session for the task"]
    Session --> Edit["Apply task edits"]
    Edit --> Verify["Run verification in Docker"]
    Verify --> Result{"Checks pass?"}
    Result -->|Yes| Commit["Commit task and update spec"]
    Commit --> More{"More tasks?"}
    More -->|Yes| Session
    More -->|No| PR["Push branch and open PR"]
    PR --> Review["Human reviews and merges"]
    Result -->|No| Retry{"Retries left?"}
    Retry -->|Yes| Logs["Return verification logs to executor"]
    Logs --> Edit
    Retry -->|No| Rollback["Roll back current task and report failure"]
```

1. **Fetch and clone.** Host par GitHub API se issue fetch karo, target repo clone karo aur working branch banao.
2. **Analyze and plan.** Spec agent tool loop mein `list_files`, `search_code` aur `read_file` use karke T1, T2 aur aage ke tasks wala Markdown spec banaye.
3. **Get human approval.** CLI par user spec review karega. User approve, decline ya revision request kar sakta hai.
4. **Execute one task.** Orchestrator fresh LLM session ko updated spec aur available previous-task diff dega. Executor `edit_file` ke through task apply karega.
5. **Verify, retry and commit.** Final v1 flow mein `run_tests()` Docker container mein Ruff, mypy aur pytest chalayega. Failure par current executor ko logs aur up to three retries milenge. Retries exhaust hone par current task ke edits roll back honge, pehle ke verified commits preserve honge, aur CLI logs aur context dikhakar rukega. Success par task commit hoga aur spec mein `[x]` mark karke flow aage badhega.
6. **Open the pull request.** Saare tasks commit hone par branch push hogi aur GitHub API se PR khulega. Human PR review aur merge karega.

## 4. Architecture Decision Records

### ADR-01. Human approval before execution

**Decision.** File edits shuru hone se pehle CLI par spec approval lo.

**Rationale.** GitHub issues mein requirements unclear ho sakti hain. Spec review se human assumptions aur task boundaries implementation se pehle check kar sakta hai. Fully autonomous issue-to-PR execution v1 ke scope se bahar hai.

### ADR-02. Local Git clone

**Decision.** Target repo locally clone karke ek working branch use karo.

**Rationale.** Local checkout se file search, edits aur verification ek hi worktree par run ho sakte hain. Direct GitHub API edits ke saath search aur test feedback ke liye additional API calls aur CI coordination chahiye.

### ADR-03. On-demand repository search

**Decision.** Directory tree aur `list_files`, `search_code`, `read_file` tools se relevant context fetch karo.

**Rationale.** Selected files aur line ranges se token use control mein rehta hai. Full repo prompt ya vector index v1 ke liye extra cost aur complexity add karte hain.

### ADR-04. Verify and commit one task at a time

**Decision.** Har task ko individually execute, verify aur commit karo.

**Rationale.** Chhote changes se failures ka source pinpoint karna aur last verified commit preserve karna easy hota hai. Rollback ko current task ke changes tak scope karo. `git checkout -- .` working tree mein tracked paths ko index se restore karta hai. Nayi untracked files aur staged changes ki rollback behavior alag se handle karni padegi.

### ADR-05. Fresh executor session per task

**Decision.** Python orchestrator har task ke liye naya session kholega aur updated spec, previous-task diff aur repo access dega.

**Rationale.** Long chat history accumulate karne se purane retries aur irrelevant context naye task tak pahunchte hain. Orchestrator progress aur context ko code mein manage karega.

### ADR-06. Bounded retries for verification failures

**Decision.** Ruff, mypy aur pytest failures ke logs executor ko bhejo. Initial attempt ke baad up to three retries do, phir failure human ko report karo.

**Rationale.** Unused imports aur type mismatches jaise issues executor aksar current task mein fix kar sakta hai. Retry cap se workflow predictable rehta hai.

### ADR-07. Minimal CLI-first v1

**Decision.** V1 mein simple CLI, Markdown spec, do agents aur PR creation tak ka flow rakho.

**Rationale.** Human PR review ke saath issue-to-PR flow ship karna pehla milestone hai. Review agent, PR comment feedback, FastAPI, GitHub webhooks aur SQLite/Postgres state management phase 2 ke liye deferred hain.

### ADR-08. Add Docker behind `run_tests()`

**Decision.** Development mein apne trusted test repo par direct checks run karo. V1 hardening mein Docker verification ko `run_tests()` ke andar wire karo.

**Rationale.** Ek stable function boundary se verification environment badalne par orchestrator aur agent code ko refactor karne ki zarurat kam hogi.

## 5. Build roadmap

1. **Clone and branch.** Standalone Python script mein repo URL se `git clone` aur branch creation implement karo.
2. **Build read tools.** `tools.py` mein `list_files`, `search_code` aur `read_file` implement karo. Paths ko repo boundary ke andar constrain karo.
3. **Test tools manually.** Local `notes/` folder ki Markdown files par check karo ki expected files aur line ranges milti hain.
4. **Upgrade the spec agent.** Cloned Python repo par read tools verify karo, spec agent mein tool-calling loop add karo aur Markdown instructions update karo.
5. **Wire the CLI workflow.** `main.py` mein issue fetching, clone, spec approval, executor edits, verification retries, commits, push aur PR creation connect karo.
6. **Add Docker verification.** `run_tests()` ke checks target repo mounted container mein run karo, with `--rm` aur `--network none`.

**Phase 2.** FastAPI, GitHub webhooks aur SQLite/Postgres state se async human approval support karo. Review agent aur PR comment feedback isi phase ke liye deferred hain.
