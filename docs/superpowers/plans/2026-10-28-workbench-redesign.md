# Workbench "Ferramentas" — Plano de Implementação

> **For agentic workers:** REQUIRED SUB-SKILL: use `superpowers:subagent-driven-development` (recomendado) ou `superpowers:executing-plans` para implementar tarefa a tarefa. Os passos usam checkbox (`- [ ]`).

**Goal:** Modernizar o painel `Ferramentas` do workbench Android — uma taxonomia única de 4 fases, visual nativo mais limpo, e consolidação de controles/evidências dispersos — sem quebrar a fiação JS existente.

**Architecture:** Preservar os 7 `section.tab-content` e todos os seus IDs/handlers. Trocar apenas a navegação: a espinha de 4 fases passa a ser a nav primária; selecionar uma fase revela o *conjunto* de `#tab-*` daquela fase. O mapeamento fase→abas e a lógica de revelar ficam num módulo puro testável isolado (`web/workbench-phases.js`), como o `web/session.js`.

**Tech Stack:** HTML/CSS/JS vanilla (scripts clássicos, sem bundler). Tokens de `:root` em `web/styles.css`. Testes cliente em `node:test` + `vm` (`tests/*.test.cjs`). Sem dependências novas.

**Spec:** `docs/superpowers/specs/2026-10-28-workbench-redesign-design.md`

## Global Constraints

- Nenhuma ferramenta/capacidade é adicionada, removida ou renomeada — só reorganização e repintura.
- Contratos de DOM que não podem sumir silenciosamente: `#analysisPanel`, `#analysisToggle`, `#analysisChevron`, `#analysisToggleLabel`, `#engagementStepper`, `#evidenceCount`, `.device-controls`, atributos `data-tab`, `data-panel`, e cada `#tab-<nome>`.
- Manter `role="tablist"`/`role="tab"`, `aria-selected`, `aria-controls`, rótulos.
- Mesmos tokens de `:root`; sem cores/fonte novas fora deles.
- Bump de `?v=` em todo arquivo web alterado no `index.html`.
- `node --check` limpo em cada arquivo web JS; suíte `tests/*.test.cjs` verde ao fim.
- Mapa fase→abas (verbatim do spec): `engagement` → [`device-tools`,`files`]; `estatico` → [`reverse`]; `dinamico` → [`dast`,`frida`,`proxy`]; `evidencias` → [`evidence`]. (TLS/mTLS já vive dentro do conteúdo de `dast`/`frida`; não é um `#tab-*` próprio.)

## Review Focus

- **Fase sem abas visíveis**: se uma fase for selecionada e todas as suas abas estiverem `hidden`/`disabled` (ex.: perfil iOS), a área de conteúdo não pode ficar vazia sem aviso — Task 1 testa `tabsForPhase` retornando só os ids mapeados e Task 3 testa o fallback de "nenhuma ferramenta nesta fase".
- **Tab removida do mapa**: um `data-tab` presente no DOM mas ausente do mapa de fases ficaria órfão (inalcançável) — Task 1 testa que todo id em `PHASE_TABS` é único e que `phaseForTab` cobre os 7 ids atuais.
- **evidenceCount lido antes de existir**: o JS lê `#evidenceCount` para o estado do stepper; ao migrá-lo pro spine ele precisa continuar existindo no primeiro paint — Task 4 testa presença do `#evidenceCount` dentro do spine no HTML.
- **Grupo-rótulo órfão**: `syncActiveToolGroup()` referencia `.tool-group-label`; removê-los sem remover a chamada quebra — Task 3 remove ambos juntos e o teste de contrato (Task 2) falha se sobrar `tool-group-label`.
- **Preferência de aba persistida inválida**: `localStorage['huntmob.activeTool']` pode conter um id antigo; ao restaurar, mapear via `phaseForTab` e cair na fase 1 se desconhecido — Task 3 testa restauração com valor inexistente.

---

### Task 1: Módulo de fases (puro, testável)

**Files:**
- Create: `web/workbench-phases.js`
- Test: `tests/client_workbench_phases.test.cjs`

**Interfaces:**
- Produces: `PHASE_TABS` (objeto `{engagement:['device-tools','files'], estatico:['reverse'], dinamico:['dast','frida','proxy'], evidencias:['evidence']}`); `tabsForPhase(phase) -> string[]`; `phaseForTab(tabId) -> string` (retorna a fase dona, ou `'engagement'` se desconhecido).

- [ ] **Step 1: Escrever testes que falham** em `tests/client_workbench_phases.test.cjs` (carrega `web/workbench-phases.js` no `vm`, padrão de `tests/client_session_token.test.cjs`):
  - `tabsForPhase('dinamico')` → `['dast','frida','proxy']`.
  - `phaseForTab('proxy')` → `'dinamico'`; `phaseForTab('reverse')` → `'estatico'`.
  - `phaseForTab('inexistente')` → `'engagement'`.
  - os 7 ids atuais (`device-tools,files,reverse,dast,frida,proxy,evidence`) aparecem exatamente uma vez somando todas as fases.
- [ ] **Step 2: Rodar e ver falhar** — `node --test tests/client_workbench_phases.test.cjs`. Esperado: FAIL (arquivo ausente).
- [ ] **Step 3: Implementar** `PHASE_TABS`, `tabsForPhase`, `phaseForTab` em `web/workbench-phases.js` (função pura, sem DOM).
- [ ] **Step 4: Rodar e ver passar** — mesmo comando. Esperado: PASS.
- [ ] **Step 5: Commit** (`feat(workbench): phase→tab model`).

### Task 2: Marcação do header — espinha de 4 fases + chip de aparelho

**Files:**
- Modify: `web/index.html` (o `header.toolbox-head` e a `nav.analysis-tabs`, linhas ~93-106)
- Test: `tests/client_workbench_markup.test.cjs`

**Interfaces:**
- Consumes: ids de Task 1 só conceitualmente (o HTML referencia `data-phase`).
- Produces: um `nav.phase-spine` com 4 botões `button.phase[data-phase=...]`, cada um com `.n`/`.pn`; o passo `evidencias` contém `#evidenceCount`. O chip `#toolsDeviceIdentity` e `#toolsPlatformLabel` preservados. `#engagementStepper` mantido como id no novo spine (compat). Os 7 `button[data-tab]` continuam existindo porém deixam de ser a nav visível (viram controle interno, `hidden` por padrão e dirigidos pelo JS) — preservando os handlers.

- [ ] **Step 1: Escrever teste de contrato que falha** em `tests/client_workbench_markup.test.cjs` (lê `web/index.html` como string):
  - contém `data-phase="engagement"`, `"estatico"`, `"dinamico"`, `"evidencias"`.
  - `#evidenceCount` aparece dentro do bloco do spine (após `phase-spine`).
  - NÃO contém mais `tool-group-label`.
  - ainda contém `id="analysisPanel"`, `id="analysisToggle"`, `id="evidenceCount"`, e os 7 `data-tab="..."`.
- [ ] **Step 2: Rodar e ver falhar** — `node --test tests/client_workbench_markup.test.cjs`. Esperado: FAIL.
- [ ] **Step 3: Reescrever** o `header.toolbox-head`/nav no `index.html`: espinha `nav.phase-spine` com os 4 `button.phase`; chip de aparelho (dot + `#toolsDeviceIdentity` + badge de perfil); os 7 `button[data-tab]` ficam num container `hidden` (`.tool-router`) mantendo `role="tab"`/`aria-controls`.
- [ ] **Step 4: Rodar e ver passar**; `node --check` não se aplica a HTML — validar abrindo servido no Step de verificação final.
- [ ] **Step 5: Commit** (`feat(workbench): 4-phase spine markup`).

### Task 3: Rewire do JS — fase revela conjunto de abas

**Files:**
- Modify: `web/index.html` (adicionar `<script src="workbench-phases.js?v=runtime-107-workbench">` antes de `app.js`)
- Modify: `web/app.js` (bloco de troca de aba/stepper ~450-520 e toggle)
- Test: `tests/client_workbench_phases.test.cjs` (estende Task 1 com a função de revelar)

**Interfaces:**
- Consumes: `PHASE_TABS`/`tabsForPhase`/`phaseForTab` (Task 1).
- Produces: `revealPhase(phase, doc)` — função pura-ish que, dado o `document` (injetável no teste via stub mínimo), marca `button.phase[data-phase=phase]` ativo, mostra os `#tab-<id>` de `tabsForPhase(phase)` e esconde os demais, e devolve a lista de ids revelados. `syncActiveToolGroup()` é **removida** junto com os rótulos.

- [ ] **Step 1: Estender o teste** (`client_workbench_phases.test.cjs`) com casos de `revealPhase` usando um `document` stub (querySelector/querySelectorAll sobre um conjunto fixo de nós fake com `classList`):
  - `revealPhase('dinamico', stub)` revela exatamente `tab-dast,tab-frida,tab-proxy` e esconde `tab-device-tools`.
  - fase cujos nós-alvo estão todos `hidden` → devolve `[]` (Task owns fallback visual no app).
  - restauração com `huntmob.activeTool='xxx'` desconhecido cai em `'engagement'` via `phaseForTab`.
- [ ] **Step 2: Rodar e ver falhar** — `node --test tests/client_workbench_phases.test.cjs`. Esperado: FAIL (`revealPhase` indefinida).
- [ ] **Step 3: Implementar** `revealPhase` em `web/workbench-phases.js`; no `app.js`, trocar o listener das abas pelo listener das fases (`button.phase` → `revealPhase`), remover `syncActiveToolGroup()` e suas chamadas, manter a sincronização de estado do stepper (`li[data-phase].dataset.state`) lendo `#evidenceCount`, e manter o `data-step-tab`/`data-view` apontando pro novo fluxo. Registrar `workbench-phases.js` no `index.html`.
- [ ] **Step 4: Rodar e ver passar**; `node --check web/app.js web/workbench-phases.js`.
- [ ] **Step 5: Commit** (`feat(workbench): phase-driven tab reveal`).

### Task 4: Consolidar evidências e controles dispersos

**Files:**
- Modify: `web/index.html` (remover o `button.icon-button` de Evidências do header do topo, ~linha 19; garantir `#evidenceCount` só no spine)
- Modify: `web/app.js` (qualquer referência ao botão removido)
- Test: `tests/client_workbench_markup.test.cjs` (estende Task 2)

- [ ] **Step 1: Estender teste de contrato**: `#evidenceCount` aparece exatamente **uma** vez no HTML; o header do topo não contém mais `aria-label="Abrir evidências"`.
- [ ] **Step 2: Rodar e ver falhar** — `node --test tests/client_workbench_markup.test.cjs`. Esperado: FAIL.
- [ ] **Step 3: Remover** o ícone de evidências do header; se o `app.js` tinha handler nele, redirecionar para abrir a fase `evidencias` via `revealPhase`.
- [ ] **Step 4: Rodar e ver passar**; `node --check web/app.js`.
- [ ] **Step 5: Commit** (`feat(workbench): consolidate evidence into spine`).

### Task 5: Repintura CSS (visual)

**Files:**
- Modify: `web/styles.css` (regras de `.analysis-panel`, `.toolbox-head`, nav; adicionar `.phase-spine`, `.phase`, `.device-chip`, `.deck`/tiles, cards)

Nota TDD: mudança puramente visual, sem lógica — sem teste unitário (exceção de CSS acordada); verificada por inspeção servida no Step final e pela suíte cliente seguir verde.

- [ ] **Step 1: Implementar** as classes do mockup (`scratchpad/workbench-mock.html`) em `styles.css` usando os tokens de `:root`: `.phase-spine` (grid 4col), estados `.phase.active/.done`, `.device-chip` com dot/badge, `.deck`/`.tool` com estado armado e hover, cards. Remover regras mortas de `.tool-group-label`.
- [ ] **Step 2: Verificar sintaxe** — abrir servido (Step de verificação final); sem erros de console de CSS.
- [ ] **Step 3: Commit** (`style(workbench): modernized panel visuals`).

### Task 6: Cache-bust + verificação completa

**Files:**
- Modify: `web/index.html` (bump `?v=` de `app.js`, `styles.css`, e novos scripts para `runtime-107-workbench`)

- [ ] **Step 1: Bump** das versões `?v=` dos arquivos alterados.
- [ ] **Step 2: Suíte cliente completa** — `node --test tests/*.test.cjs`. Esperado: tudo PASS.
- [ ] **Step 3: Sintaxe** — `node --check` em `web/session.js web/app.js web/ios.js web/workbench-phases.js`.
- [ ] **Step 4: Servir e inspecionar** — rebuild da imagem UI (`docker compose up -d --build ui`), confirmar `GET /workbench-phases.js` → 200 e o painel renderizado (hard reload). Comparar com o mockup.
- [ ] **Step 5: Commit** (`chore(workbench): cache-bust and verify`).
