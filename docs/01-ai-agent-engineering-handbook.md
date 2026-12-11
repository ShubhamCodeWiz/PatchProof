# AI Agent Engineering Handbook

*Revision aur kisi junior developer ko sikhane ke liye ek general learning guide.*

PatchProof mein ye ideas kaise apply honge, uske liye [architecture aur ADRs](02-patchproof-architecture-and-adrs.md) dekho.

## 1. Spec-Driven Development (SDD)

### Vague prompts kahan fail hote hain?

“Add authentication” jaise prompt mein kaafi decisions chhupe hote hain. JWT ya OAuth? Token expiry kitni? Kaun-si library? Agar agent khud guess kare, toh uske decisions codebase ke patterns se mismatch ho sakte hain. Ye problems aksar PR review mein dikhti hain.

### AI spec mein kya hona chahiye?

AI spec code likhne se pehle banaya gaya chhota implementation plan hai. Ye expected behavior aur implementation ki boundaries clear karta hai.

1. **What and why.** Kya banana hai aur kyun, taaki agent chhote implementation decisions sahi context mein le.
2. **Constraints aur out-of-scope.** Jaise “koi nayi dependency mat install karo,” “database schema mat chhuo,” aur “password reset out of scope hai.”
3. **Discrete tasks.** Kaam ko T1, T2, T3 mein todo. Har task mein expected change, relevant files aur verification steps likho.

| Document | Audience | Kaam | Solo developer ke liye |
| --- | --- | --- | --- |
| PRD | PMs aur stakeholders | Kya banana hai, kyun, aur business value kya hai | Chhote kaam ke liye GitHub issue ya short note kaafi ho sakta hai |
| Tech Design Doc | Software engineers | Architecture, scalability aur security decisions samjhana | Complex changes mein useful |
| AI Spec | AI coding agent | Implement aur verify karne ke liye task-by-task plan dena | Agent ke saath kaam karne ka starting point |

### Spec ko kaise use karein?

1. **Draft.** Agent ko template ya metaprompt dekar initial spec banwao.
2. **Review.** Code likhne se pehle assumptions, libraries aur verification steps check karo.
3. **Iterate.** Zarurat ho toh spec update karo. T1 ke baad koi assumption galat nikle, toh agle task se pehle spec revise karo.
4. **Execute.** Ek task complete aur verify karke agle task par jao.

Local Markdown file se shuru karo. GitHub Spec Kit, Kira ya OpenSpec jaise frameworks tab consider karo jab project ko unki extra structure ki zarurat ho.

Source reference in the original notes. [Owain Lewis — How I Code With AI Agents](https://www.youtube.com/watch?v=RhaF4LVAVng)

## 2. One-shot script aur tool-calling agent

**One-shot script.** Prompt bhejo, ek response lo aur program khatam.

**Tool-calling agent.** Python task aur available tools model ko bhejta hai. Model `list_files()` ya `read_file("auth.py")` jaise tool calls maang sakta hai. Python tool run karke result model ko deta hai. Model phir agla tool maang sakta hai ya task finish kar sakta hai.

```mermaid
flowchart TD
    Start["Send task and tool definitions to the model"] --> Reply{"Model requests a tool?"}
    Reply -->|No| Done["Return final response"]
    Reply -->|Yes| Budget{"Iteration budget remaining?"}
    Budget -->|No| Stop["Stop and report the limit"]
    Budget -->|Yes| Tool["Run tool in Python"]
    Tool --> Result["Send tool result or error back to the model"]
    Result --> Reply
```

Orchestration, Git commands aur Docker lifecycle normal Python code mein rakho. Model ka kaam task samajhna aur zarurat ke hisaab se available tools choose karna hai. 80/20 ko ek rule of thumb samjho. Agent project ka zyada effort backend engineering mein lagta hai.

## 3. Coding agents andar se kaise kaam karte hain?

### On-demand repository search

Directory tree se start karo. Agent ko `list_files()`, `search_code(keyword)` aur `read_file(path, start_line, end_line)` do. Search ke andar `grep` ya `ripgrep` use ho sakta hai. Agent relevant files aur line ranges padhta hai, jisse prompt ka size control mein rehta hai. Chhote aur medium repos ke liye ye vector database ya RAG add karne se pehle try karne layak approach hai.

### Targeted file edits

`edit_file(file_path, old_text, new_text)` mein model sirf replace hone wala text aur replacement bhejta hai. Python pehle exact match check karta hai aur phir `content.replace(old_text, new_text, 1)` jaisi operation chala sakta hai. Agar indentation ya text mismatch ho, toh error model ko wapas bhejo taaki woh file dobara padh sake. Ek response mein multiple tool calls aa sakte hain, jaise alag files ke edits.

### Har task ke liye fresh session

T1, T2 aur T3 ke liye alag sessions rakhne se purane errors, retries aur irrelevant context carry forward kam hota hai. Orchestrator agle task ko ye inputs deta hai.

- Updated spec, jaise `[x] T1` aur `[ ] T2`
- Pichle task ka Git diff, jaise `git diff HEAD~1 HEAD`
- Current codebase tak tool access

Git diff deterministic command se banta hai. Diff ka text model ko bhejne par woh input context ka hissa ban jata hai.

## 4. Verification, sandboxing aur state

### Static checks aur functional verification

- **Static checks.** Python mein syntax checks, Ruff se linting aur mypy se type checking alag checks hain. Import errors catch karne ke liye relevant modules import karne padte hain, seedhe ya tests ke through.
- **Functional checks.** Pytest se expected behavior verify karo. Upload limit ke test mein oversized file ke liye exact `413` aur valid upload ke liye expected success status assert karo. Sirf “`500` nahi aaya” check karne se `404` bhi pass ho sakta hai.
- **Regression tests.** Bug ko reproduce karne wala useful test commit karo taaki fix future changes ke baad bhi verify hota rahe.

### `.env`, `venv` aur Docker

| Term | Kaam | Security boundary |
| --- | --- | --- |
| `.env` | API keys aur configuration rakhne wali plaintext file | File permissions aur Git ignore jaise controls se protect karo |
| `venv` | Python packages aur interpreter environment ko manage karta hai | Code host process ki permissions ke saath run hota hai |
| Docker container | Process, filesystem aur network isolation configure karta hai | Isolation mounts, permissions aur runtime configuration par depend karti hai |

`pytest` test aur application code execute karta hai. Untrusted code ko host par chalane se woh host process ki permissions ke andar files padh ya change kar sakta hai. PatchProof ke planned setup mein agent host par run karega aur repo tools paths ko clone ke andar constrain karenge. Verification container mein sirf target repo mount hogi aur host secrets pass nahi honge. `--network none` network disable karta hai, `--memory 512m` ek example memory limit hai aur `--rm` exit ke baad container remove karta hai. Writable mount mein changes container exit ke baad bhi reh sakte hain.

### Async approval ke liye state

Agar human approval ke liye ghanton rukna ho, toh SQLite ya Postgres mein `issue_id`, `status`, `spec` aur `current_task` save karo. Webhook ya approval signal aane par process saved state se resume kar sakta hai.

## 5. Interview aur learning notes

- **Circuit breaker.** Distributed system mein failing service par requests temporarily rokta hai. Common states Closed, Open aur Half-Open hain.
- **Agent loop limits.** `max_retries`, `max_iterations` aur token budgets runaway execution aur cost control karte hain.
- **Recognition aur practice.** Agent loop ya `tools.py` padhne ke baad core logic khud likh kar dekho.
- **15-minute debug rule.** Error aane par AI se help lene se pehle stack trace aur logs khud inspect karo.
