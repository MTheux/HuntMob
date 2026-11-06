# Inferno Windows worker v0.1 — 2026-11-02

## Estado

Inferno upstream declara suporte a Windows, mas não mantém um guia oficial
completo. O HuntMob trata Windows como worker experimental de pesquisa, não
como um Apple Simulator equivalente ou runtime iOS pronto.

Estados aceitos:

1. `toolchain-required`: MSYS2/WSL2 não foi encontrado.
2. `build-required`: toolchain encontrado; motor ainda não foi compilado e
   vinculado a um receipt.
3. `compiled`: binário fixado passou por revision pin, SHA-256, `--version` e
   inventário da máquina `t8030`.
4. `boot-validated`: somente depois de evidência independente de boot normal.
5. `app-validated`: somente depois de SpringBoard e fixture IPA autorizada.

Nenhum estado anterior pode ser promovido automaticamente para o seguinte.

## Probe no Windows

Na raiz do HuntMob, usando Python com `src` no path:

```powershell
$env:PYTHONPATH = "src"
python scripts/probe_ios_inferno_windows.py
```

O probe é read-only: não instala MSYS2/WSL2, não baixa firmware, não inicia
QEMU e não acessa dispositivos.

## Build nativo MSYS2

Depois de clonar o repositório fixado e instalar os pacotes UCRT64 revisados,
execute no PowerShell do worker Windows:

```powershell
.\scripts\build_ios_inferno_windows.ps1
```

O script recusa fonte suja e diretório de saída existente. Ele cria um worktree
no commit fixado, compila `qemu-system-aarch64.exe`, executa `--version` e
`-machine help`, exige `t8030` e grava SHA-256 no receipt. O receipt permanece
`ready: false`: essa etapa comprova somente o motor, não o boot do guest.

Se o binário já foi compilado antes de instalar a versão atual do script,
registre o build existente sem recompilar ou apagar a pasta de saída:

```powershell
.\scripts\register_ios_inferno_windows.ps1
```

O registro exige o commit fixado e fonte limpa, executa `--version` e
`-machine help`, calcula SHA-256 e grava o receipt em UTF-8 sem BOM.
O probe do HuntMob confere o commit e o hash antes de exibir `compiled`.

## Topologia prevista

- Native MSYS2: caminho preferencial para um futuro build Windows reproduzível.
- WSL2: alternativa experimental; preparação APFS continua separada e sem
  promessa de interface gráfica ou performance.
- Firmware Apple: fornecido pelo operador, nunca versionado ou distribuído.
- Receipts: `%LOCALAPPDATA%\HuntMob\research\ios-engine\build-receipt.json`.
- Fonte: `%LOCALAPPDATA%\HuntMob\research\Inferno`, no commit fixado em
  `components/ios-engine/upstream.json`.

## Validação no Windows em 2026-11-06

No worker Windows x64 via DuoDesk, o build nativo terminou com
`BUILD_EXIT_CODE=0` e produziu `qemu-system-aarch64.exe`. O executável
respondeu a `--version` como ChefKiss Inferno e listou `teamt8030` para
Apple T8030 SoC (iPhone 11). O SHA-256 foi verificado e o registro terminou
com `REGISTER_EXIT_CODE=0`, `state: compiled`, `ready: false`.

Essa evidência cobre a compilação e o inventário do motor. Ainda não houve
boot de firmware, SpringBoard ou execução de IPA.

## Gates pendentes

- receita de dependências MSYS2 reproduzível e revisada;
- restauração/boot com firmware legalmente obtido pelo operador;
- SpringBoard, input, framebuffer, rede e execução de fixture IPA;
- integração de receipts dinâmicos ao REA sem promover candidatos a achados.

Windows continua `experimental` até esses gates serem reproduzidos em um
worker Windows real.
