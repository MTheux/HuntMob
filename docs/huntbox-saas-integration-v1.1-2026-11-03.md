# Integração HuntBox / HuntMob — v1.1 — 2026-11-03

Implementada localmente a camada inicial de acesso por pedido. Substitui o estado
de proposta da v1.0 apenas para os itens descritos abaixo; não declara implantação SaaS.

- HuntBox calcula plataformas elegíveis a partir do pedido mobile persistido.
- Web, API, rede, plataforma ausente e valores inválidos ficam sem entrada e sem acesso via API.
- Cada chamada de runtime verifica usuário, empresa, pedido, aprovação e estado ativo.
- Backend autentica o worker e confere seu vínculo; não entrega segredo ao browser.
- Worker dedicado exige headers de empresa/pedido/plataforma e HOME vinculado.
- Android tem ponte de UI/API. iOS permanece explicitamente indisponível na UI atual.
- Sem configuração, não existe fallback para o laboratório pessoal do operador.

Arquivos principais HuntMob: `huntbox_binding.py`, gate em `ui.py`, launcher
`scripts/run-huntbox-worker.py` e testes de fronteira HTTP.

A configuração e o rollback estão documentados no repositório HuntBox em
`docs/operations/huntmob-integration-v1.0-2026-11-03.md`.

Limites: não há provisionamento automático, quotas distribuídas ou interrupção
automática de jobs já iniciados após revogação. Companheiros, MCP e acesso remoto
não são expostos pela ponte. Workers de produção exigem isolamento de sistema,
ADB e rede, além da separação de arquivos. Nenhum dispositivo foi iniciado e nenhum
app real foi testado nesta entrega.
