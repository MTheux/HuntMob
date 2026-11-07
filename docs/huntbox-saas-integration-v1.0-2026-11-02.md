# Integração HuntBox SaaS / HuntMob — v1.0 — 2026-11-02

Status: especificação proposta; não representa integração implementada ou implantada.

## Estado verificado

HuntBox recebe TestType e arquivos ApkFile/IpaFile em CreateEngagementRequest.
PartnerService normaliza TestType e trata anexos APK/IPA quando o tipo é mobile.
HuntMob possui gateway local, workers e estado local de laboratórios. Esses
contratos ainda precisam de uma fronteira de autorização multi-tenant.

## Regra de produto

O HuntMob só pode ser disponibilizado dentro de um pedido de pentest mobile
com plataforma Android ou iOS explicitamente selecionada e persistida.
Tipo desconhecido, plataforma ausente e qualquer pentest não mobile ficam bloqueados.
Não inferir elegibilidade apenas pela extensão de um arquivo enviado.

| Pedido | Plataforma | Laboratório elegível |
| --- | --- | --- |
| Mobile | Android | Android |
| Mobile | iOS | iOS |
| Mobile | Android e iOS, se suportado pelo pedido | Uma sessão separada por plataforma |
| Mobile | Ausente ou inválida | Nenhum |
| Qualquer outro tipo | Qualquer valor | Nenhum |

A elegibilidade exibe o recurso; não provisiona nem inicia emuladores.
O cliente inicia a sessão por ação explícita. Worker indisponível deve aparecer
como indisponível, sem simular um dispositivo pronto. iOS deve identificar o
provider como Simulator ou dispositivo real e suas limitações de compatibilidade.

## Autorização no servidor

Antes de criar, retomar, controlar, transmitir ou baixar evidências de uma sessão:

1. Validar sessão HuntBox e vínculo do usuário com a empresa do pedido.
2. Carregar pedido e plataforma do banco; ignorar claims de elegibilidade do navegador.
3. Exigir tipo mobile e plataforma explicitamente habilitada no pedido.
4. Validar permissão para a ação, autorização vigente, escopo do app e estado do pedido.
5. Validar orçamento, concorrência e capacidade do worker antes de reservar recursos.
6. Emitir job limitado à empresa, pedido, sessão, plataforma, artefato e ação, com expiração.
7. Worker verifica autenticidade, validade e proteção contra replay antes de executar.

O backend retorna 403 para acesso negado e 409 para pedido ou sessão em estado
incompatível, conforme a política existente de não revelar recursos de outra empresa.
Nenhum endpoint pode depender apenas de um botão oculto ou de authorized=true enviado pelo cliente.

## Componentes a implementar

- HuntBox: persistência explícita de plataformas no pedido e serviço central de elegibilidade.
- API: criação, consulta, parada e encerramento de sessões, sempre com autorização por recurso.
- Fila: reserva atômica, idempotência, cotas por empresa e limites por pedido.
- Workers: Android Linux/KVM e pool iOS em infraestrutura compatível; rede privada autenticada.
- Isolamento: ambiente descartável por sessão; não compartilhar current.json, ADB,
  volumes graváveis, CA de proxy, cookies ou credenciais entre clientes.
- Rede: impedir acesso ao control plane, metadados cloud e outras sessões;
  aplicar destinos autorizados conforme o escopo, incluindo redes privadas quando aprovadas.
- Stream/input: credencial temporária vinculada à sessão e ao usuário, revogável;
  não expor ADB, simctl, shell ou portas do worker ao cliente.
- Evidências: armazenamento e autorização por empresa/pedido/sessão, hashes,
  retenção, downloads temporários e auditoria sem tokens ou conteúdo sensível.
- Lifecycle: timeout de inatividade, duração máxima, limpeza verificável e recuperação
  de recursos órfãos. Perda de autorização deve interromper controle e execução.

## Fluxo do cliente

Selecionar pentest mobile → escolher Android/iOS → anexar app compatível →
validar escopo e autorização → abrir pedido → iniciar laboratório → acompanhar
fila e preparação → operar dispositivo → salvar evidências → encerrar sessão.

APK e IPA são entradas não confiáveis: validar tamanho, formato real e processamento
isolado. Um IPA de dispositivo não deve ser apresentado como executável no Simulator
sem verificar compatibilidade do build.

## Critérios de aceite

- Pedido web/API/infra: nenhuma sessão HuntMob criada, inclusive por chamada direta.
- Pedido Android: iOS bloqueado; pedido iOS: Android bloqueado.
- Plataforma ausente, inválida ou manipulada no request: bloqueio.
- Usuário de outra empresa: sem controle, stream ou download de evidências.
- Cliente não altera tipo/plataforma para ampliar permissões por payload de sessão.
- Selecionar mobile não inicia VM nem gera cobrança de execução automaticamente.
- Repetir criação não duplica sessão ou reserva; concorrência respeita cotas.
- Autorização expirada/revogada: novos comandos bloqueados e sessão encerrada conforme política.
- Parada, expiração ou falha do worker: recursos liberados e evidências preservadas conforme retenção.
- Rollback: feature flag desliga novas sessões, revoga acesso e drena sessões existentes
  sem apagar evidências; manter o fluxo anterior de anexos e análise estática.

## Entrega incremental

1. Contrato de plataforma, elegibilidade e testes negativos no backend HuntBox.
2. Análise estática isolada com evidências dentro do pedido.
3. Android remoto com fila, cotas, streaming e limpeza validados.
4. iOS com provider compatível e capacidades verificadas separadamente.

Não habilitar o recurso para clientes antes de validar isolamento entre empresas,
revogação e limpeza ponta a ponta. Esta inspeção não validou boot de dispositivos,
capacidade de produção, custos ou a integração entre os dois sistemas.
