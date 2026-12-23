# Santa Rubi Label Studio v1.3.0 — Etiquetas de anéis

**Data:** 2026-12-23
**Tag:** `v1.3.0`
**Código homologado:** commit `7b03ccfd8316c6542ae2d3ff81ac8b1b9718bca7`
**Executável:** `Santa Rubi Label Studio.exe`, 19.540.900 bytes, Windows x64,
não assinado (NotSigned)
**SHA-256:** `AD9AA3F72A19BCA020746C561D4A4D6C35B79BF360509632D217CA7097FD30C7`
**Versão anterior:** v1.2.0, SHA-256
`B376C3974292D2BB05E7CEAC6A826B1BDC425FCB3C28763E95B81DC0C1A2C684`

Aprovada em quatro rodadas de revisão técnica independente e na homologação
física da diretoria. O commit da tag só acrescenta documentação ao commit
homologado: nenhum arquivo de código, teste ou build difere de `7b03ccf`.

## Funcionalidades

- **Etiqueta especial de anéis, 95 × 12 mm**: BOPP, uma coluna, 203 dpi,
  alça adesiva à direita (`ZplBuilder.build_ring()`).
- **Reconhecimento automático** de ANEL, ANEL REGULÁVEL, ANEL SOLITÁRIO e
  ALIANÇA (com complementos e plurais) pelos campos de classificação,
  ignorando caixa e acentos. A descrição livre não muda o modelo.
- **Faces invertidas**: numeração, material e preço na primeira face; código
  de barras, código e descrição na segunda, antes da alça. Assim a ponta
  adesiva não cobre o código de barras. A alça de 35 mm fica sem impressão.
- **Material** impresso a partir da planilha: BANHADO OURO, BANHADO PRATA,
  AÇO INOX - PRATA, AÇO INOX - DOURADO e PRATA 925. Material ausente ou
  conflitante bloqueia só o lote de anéis e informa o código.
- **Separação dos lotes por tipo de etiqueta**: antes de imprimir, o operador
  escolhe o rolo (Padrão 30 × 15 mm, 3 colunas, ou Anel 95 × 12 mm, 1
  coluna). Após a impressão, saem da fila apenas as quantidades do lote
  confirmado.
- **Etiqueta convencional preservada integralmente**: o ZPL convencional é
  byte a byte idêntico ao da v1.2.0.
- **Classificação e conflitos entre Excel e Jueri**:
  - o mesmo código vindo das duas origens é consolidado; vale o cadastro do
    Excel e as quantidades são somadas;
  - divergências de descrição, preço, numeração, categoria, classificação ou
    material são apresentadas ao operador, que escolhe a origem ou cancela;
  - anel identificado sem tipo ou material completos fica no grupo de
    pendentes e só imprime no modelo Padrão após escolha e confirmação;
  - a identificação de anel atravessa consolidações sucessivas, e o aviso
    cita a origem real (planilha Excel ou Jueri);
  - a classificação do Jueri é resolvida na pesquisa: incluir na fila não faz
    requisições, e categorias renomeadas ou criadas são reconhecidas na
    pesquisa seguinte.

## Evidências

Executadas sobre o commit `7b03ccf`:

- 743 testes automatizados, todos aprovados, sem testes ignorados.
- ZPL convencional comparado com a v1.2.0 (`c65255c`): 70.257 comandos,
  zero divergências.
- ZPL de anéis comparado com o layout homologado (`fa80d49`): 1.054 comandos,
  zero divergências.
- Build oficial (`scripts/build_release.py`) e smoke test isolado: 5 de 5
  aprovados.
- Smoke test do executável instalado em produção: 5 de 5 aprovados.

Os testes usam API e impressora simuladas. A impressão física foi homologada
pela diretoria.

## Instalação de produção

A partir da v1.3.0, o atalho da equipe abre diretamente o executável
homologado, e não mais o Launcher de desenvolvimento, que recompila o
código-fonte:

```text
%LOCALAPPDATA%\Programs\Santa Rubi Label Studio\
    v1.3.0\Santa Rubi Label Studio.exe   (em uso)
    v1.2.0\Santa Rubi Label Studio.exe   (rollback)
    backup-pre-v1.3.0-AAAAMMDD\          (configuração e atalho anteriores)
    ATUALIZAR_v1.3.0.ps1
    ROLLBACK_v1.2.0.ps1
    LEIA-ME_INSTALACAO.txt
```

As configurações continuam em `%LOCALAPPDATA%\Santa Rubi Label Studio\`:
impressora, planilha, credenciais do Jueri e preferências. As duas versões
usam a mesma configuração, sem conversão.

Para instalar em outro computador:

1. Copie `Santa Rubi Label Studio.exe` desta release para
   `%LOCALAPPDATA%\Programs\Santa Rubi Label Studio\v1.3.0\`.
2. Confira o SHA-256 (`Get-FileHash`) com o valor acima.
3. Aponte o atalho da equipe para esse arquivo.

## Rollback para a v1.2.0

1. Feche o programa.
2. Execute `ROLLBACK_v1.2.0.ps1` (botão direito > Executar com o
   PowerShell). O script confere o SHA-256 da v1.2.0 e aponta o atalho para
   ela.
3. Abra pelo atalho de sempre.

Sem o script: nas propriedades do atalho, troque o destino para
`%LOCALAPPDATA%\Programs\Santa Rubi Label Studio\v1.2.0\Santa Rubi Label Studio.exe`.
O executável da v1.2.0 também está no repositório local, em
`release/v1.2.0/`.

Configurações, planilha e impressora não precisam de ajuste. Para voltar à
v1.3.0, execute `ATUALIZAR_v1.3.0.ps1`.

## Limitações conhecidas

- Categoria já conhecida que seja renomeada no Jueri enquanto o operador
  permanece na aba só é reconhecida depois de voltar à aba ou reabrir
  Configurações.
- Um ID de classificação que não está na lista do Jueri gera uma requisição
  extra de categorias nas pesquisas que o contêm, e o produto exige
  confirmação para imprimir no modelo Padrão.
- O executável não tem assinatura digital.
