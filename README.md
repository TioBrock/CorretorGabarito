# CorretorGabarito

Motor de visão computacional (OMR) para geração e leitura segura de folhas de resposta (gabaritos).

> **Aviso importante:** O foco principal deste projeto é o **back-end** (`omr_core/` e `omr_api/`), responsável pela geração dos modelos, detecção de marcadores, retificação de perspectiva, leitura de bolhas e API de processamento.
>
> O **front-end** (`omr_api/web/`) **não é o produto principal**: trata-se apenas de uma interface simples para **testar e visualizar** o funcionamento do motor de processamento em tempo real.

A leitura automática segue bloqueada para correção definitiva até a calibração com fotos de folhas impressas reais.

## Arquitetura

- **`omr_core/` (Principal):** Motor de processamento OMR — geração de modelos PDF/PNG com marcadores ArUco e QR, detecção, retificação de imagem, leitura de bolhas e classificação de estados (`marcada`, `branco`, `multipla`, `duvidosa`).
- **`omr_api/` (Principal):** API REST em FastAPI que expõe o motor de leitura, cadastro de avaliações/turmas, processamento em lote e exportação de resultados. Os dados ficam em PostgreSQL (Neon).
- **`omr_api/web/` (Secundário):** Interface web auxiliar apenas para testes rápidos e visualização do fluxo.

## Instalação

Requer Python 3.14. As dependências de desenho, visão computacional, API e banco estão fixadas em `pyproject.toml`.

```bash
python3.14 -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[test]'
```

Crie o banco PostgreSQL no [Neon](https://neon.tech), copie a connection string do painel e configure o `.env` na raiz do projeto:

```bash
cp .env.example .env
# Edite OMR_API_KEY e OMR_DATABASE_URL (a URL do Neon já inclui sslmode=require).
```

O `.env` é carregado automaticamente na inicialização. Use um projeto/banco dedicado ao CorretorGabarito no Neon. As tabelas são criadas na primeira execução (`CREATE TABLE IF NOT EXISTS`); bancos SQLite existentes não são migrados automaticamente. Para produção, prefira a connection string com pooling do Neon (`-pooler` no host).

## Gerar modelos

```bash
python -m omr_core.generate --questions 10 --choices 5 --title "Avaliação" --out-dir samples
```

O comando grava `samples/template_layout_v2_q10_c5.json` e `samples/template_v2_q10_c5_A4.pdf`. O JSON guarda as coordenadas do modelo. A folha usa bolhas de 4,2 mm, chamada em duas linhas de 0 a 9, grade dimensionada para a quantidade de questões e quatro marcadores ArUco.

`--print-size A5`, `A6` e `A7` reduz todas as medidas na mesma proporção. Para montar várias cópias recortáveis em uma folha A4, inclusive o perfil de doze folhas:

```bash
python -m omr_core.generate --questions 90 --choices 5 --title "Avaliação" --a4-sheet 12 --out-dir samples
```

O perfil de doze cópias organiza as folhas em uma grade 3 × 4. Cada folha fica a 25% da dimensão linear original e as bolhas de 4,2 mm ficam com 1,05 mm. Imprima em tamanho real (100%) e recorte antes de ler; o leitor processa uma folha por imagem. Esse perfil economiza papel, mas o preenchimento e a captura ainda precisam de validação em papel. Os perfis A5, A6 e A7 mantêm a escala proporcional.

## API e interface

Defina a chave e a URL do PostgreSQL/Neon antes de iniciar o serviço (ou use o `.env`):

```bash
export OMR_API_KEY='troque-por-uma-chave-local'
export OMR_DATABASE_URL='postgresql://usuario:senha@ep-exemplo-pooler.us-east-2.aws.neon.tech/neondb?sslmode=require'
omr-api
```

Abra `http://127.0.0.1:8000/`. A interface permite criar avaliações, importar turmas por linhas CSV, baixar modelos PDF/PNG, capturar pela câmera ou enviar uma imagem e revisar respostas. No CSV, use `nome,série,número_chamada,matrícula_opcional` sem cabeçalho; por exemplo `Ana Silva,7º,1,mat-001`. A matrícula é opcional.

Na seção **Modelos e lotes**, uma planilha CSV/XLSX com cabeçalho `nome,serie,turma,numero_chamada` gera folhas individuais com nome, série, turma, chamada e QR vinculados ao cadastro. O arquivo pode sair como PDF paginado, ZIP com PDFs individuais ou ZIP com PNGs a 300 dpi. A seção **Digitalizar** aceita lotes JPG/PNG/PDF/ZIP e mostra progresso e relatório por arquivo/página. As notas podem ser exportadas em JSON ou CSV; leituras ainda não revisadas ficam identificadas como provisórias.

O serviço escuta apenas em localhost por padrão. Para câmera do celular, configure `OMR_HOST=0.0.0.0` e `OMR_PORT` conforme sua rede, mais `OMR_TLS_CERTFILE` e `OMR_TLS_KEYFILE` apontando para certificado e chave confiáveis pelo navegador do celular. O certificado precisa corresponder ao endereço usado pelo celular. A câmera do navegador exige HTTPS em dispositivos remotos. Configure o firewall para permitir apenas a rede local. A interface cria um QR temporário com validade de 10 minutos; o celular usa a mesma avaliação e turma. A prévia guia os quatro marcadores e estabilidade, então captura uma vez e aguarda o comando para preparar a próxima folha. A nitidez indicada é uma heurística de interface, não uma calibração de qualidade.

Para integrações que só precisam ler uma folha sem cadastrar avaliação/turma, a API oferece `POST /v1/preflight` com `questions`/`choices` e `POST /v1/read` com `file`, `questions`, `choices`, `title?` e `answer_key?`. Essas rotas não consultam nem gravam no banco e não salvam a imagem; a resposta traz respostas, chamada, QR, qualidade e avisos de revisão, além de `score` e `correct_count` provisórios quando o gabarito é enviado.

O passo a passo para HTTPS e confiança do certificado está em [`docs/https-local.md`](docs/https-local.md).

Veja rotas, variáveis, limites e retenção em [`docs/api-local.md`](docs/api-local.md).

## Leitura e revisão

O leitor exige os quatro marcadores, corrige orientação EXIF, retifica a página para as coordenadas do JSON e mede o escurecimento nas bolhas. Pode marcar cada resposta como `marcada`, `branco`, `multipla` ou `duvidosa`; marcas ambíguas não recebem alternativa. Os limiares em `omr_core/config/thresholds_v1.json` ainda são provisórios e derivados apenas de imagens sintéticas. Assim, toda leitura começa como `needs_review`, a nota automática fica vazia e a API não confirma acertos.

A interface mostra a imagem enviada e permite selecionar o aluno e confirmar cada resposta manualmente. Só depois de confirmar o modelo e a lista completa de questões é calculada uma nota, identificada como revisão manual. O arquivo enviado não é guardado; o PostgreSQL guarda a leitura inicial e a versão revisada, e o servidor guarda localmente (`OMR_DATA_DIR`) uma imagem retificada de auditoria, que pode conter os dados manuscritos da folha. A imagem de auditoria é removida junto com a leitura ou pela política de retenção.

## Testes e calibração

O banco deve ser PostgreSQL. Os testes unitários rodam sem banco; os testes da API criam um schema temporário isolado e o removem ao final, então precisam de uma URL de teste separada (nunca aponte para o banco de produção):

```bash
export OMR_TEST_DATABASE_URL='postgresql://usuario:senha@host.neon.tech/neondb?sslmode=require'
python -m unittest discover -s tests -v
```

Sem `OMR_TEST_DATABASE_URL` (ou `DATABASE_URL_TEST`), os testes da API são ignorados e os demais continuam rodando. Os testes automatizados verificam leitura sintética, perspectiva, estados ambíguos, escalas e rotas da API. Eles não medem precisão em papel. O roteiro [`docs/roteiro-coleta.md`](docs/roteiro-coleta.md) descreve como coletar imagens sem dados reais de alunos e separar calibração de validação. Até essa coleta existir, não há taxa de acerto real declarada.
