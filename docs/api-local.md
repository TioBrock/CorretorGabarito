# API local

A interface web e a API são servidas na mesma origem. Exceto `GET /v1/health`, as rotas exigem o cabeçalho `X-API-Key` igual à variável `OMR_API_KEY`.

## Rotas

| Método e caminho | Uso |
| --- | --- |
| `GET /health` ou `GET /v1/health` | Verifica se o serviço responde. |
| `POST /v1/classes` | Cria turma e alunos em uma operação (`name`, `students`). |
| `GET /v1/classes` | Lista turmas. |
| `GET /v1/classes/{id}/students` | Lista alunos da turma. |
| `DELETE /v1/classes/{id}` | Apaga turma e dados dependentes. |
| `POST /v1/exams` | Cria avaliação, gabarito e pesos opcionais. |
| `GET /v1/exams` | Lista avaliações. |
| `DELETE /v1/exams/{id}` | Exclui a avaliação, folhas individuais e leituras associadas. |
| `GET /v1/exams/{id}/template?format=pdf&print_size=A4&copies_per_a4=12` | Baixa o modelo PDF/PNG em A4, A5, A6 ou A7; `copies_per_a4` aceita 1, 2, 4, 6, 8 ou 12 em PDF A4. O perfil 12-up usa grade 3 × 4. |
| `POST /v1/exams/{id}/sheets/batch` | Envia CSV/XLSX e cria folhas individuais identificadas por QR, como tarefa em segundo plano. |
| `POST /v1/preflight` | Analisa uma miniatura da câmera e informa marcadores e nitidez para orientar a captura. Aceita `questions`/`choices` sem consultar o banco ou `exam_id` para compatibilidade com o cadastro. |
| `POST /v1/read` | Lê uma folha JPG/PNG sem gravar nada: recebe `file`, `questions`, `choices`, `title?`, `answer_key?` (JSON ou alternativas separadas por vírgula) e `include_overlay?`, devolve respostas, chamada, QR, qualidade, avisos e, com gabarito, acertos provisórios. Não consulta nem grava no banco. |
| `POST /v1/pairings` | Cria pareamento temporário do celular com avaliação e turma selecionadas. |
| `GET /v1/pairings/{id}` | Consulta capturas recebidas no pareamento (somente computador autenticado). |
| `POST /v1/pairings/join/{token}/preflight` | Prévia do celular autorizada pelo token temporário do QR. |
| `POST /v1/pairings/join/{token}/scans` | Envia a captura do celular na sessão pareada. |
| `POST /v1/scans` | Envia uma imagem JPG/PNG para leitura imediata ou vários arquivos/PDF/ZIP, que são enfileirados como lote. |
| `POST /v1/scans/batch` | Enfileira JPG/PNG/PDF/ZIP com `exam_id`, `class_id` e um ou mais arquivos multipart. |
| `GET /v1/jobs/{id}` | Consulta estado, progresso e relatório de geração ou leitura em lote. |
| `GET /v1/jobs/{id}/download` | Baixa o PDF/ZIP gerado ou o relatório JSON do lote. |
| `DELETE /v1/jobs/{id}` | Remove a tarefa e o arquivo produzido; em tarefas de folhas, remove também os vínculos QR criados. |
| `GET /v1/exams/{id}/results?format=pdf` | Exporta resultados em PDF, CSV ou JSON, incluindo estado da revisão e nota provisória. |
| `GET /v1/scans/{id}` | Consulta resultado salvo. |
| `GET /v1/scans/{id}/overlay` | Baixa a folha retificada com as decisões iniciais desenhadas. |
| `PATCH /v1/scans/{id}` | Confirma `student_id` e todas as respostas para calcular a nota manual. |
| `DELETE /v1/scans/{id}` | Apaga resultado da leitura. |

Os erros usam `{ "error": { "code", "message", "details" } }`. As rotas `POST /v1/preflight` (com `questions`/`choices`) e `POST /v1/read` são sem estado: não exigem avaliação cadastrada, não consultam o banco e não persistem a imagem nem o resultado. O QR é devolvido como lido; divergência de `layout_id` gera o aviso `qr_layout_mismatch` sem recusar a leitura. Limites de avaliação: 1 a 100 questões e 2 a 5 alternativas. O gabarito precisa ter uma entrada por questão; `null` representa anulada. Cada linha de turma exige nome, série e chamada única entre 0 e 99.

## Geração e leitura em lote

O CSV/XLSX de folhas individuais deve ter cabeçalhos `nome`, `serie`, `turma` e `numero_chamada`; `matricula` é opcional. Os cabeçalhos aceitam acentos, espaços e diferenças entre maiúsculas/minúsculas. Cada linha é conferida contra o aluno já cadastrado por turma, série, chamada e nome. O relatório aponta linhas inválidas, duplicadas ou que não correspondem ao cadastro. O limite é 5.000 linhas e 20 MB por planilha. Envie como multipart com os campos `file` e `output_format`, que aceita `pdf`, `pdf_zip` ou `png_zip`.

O formato `pdf` produz um único PDF com uma folha por página; `pdf_zip` produz PDFs separados; `png_zip` produz imagens PNG a 300 dpi. A resposta inicial é HTTP 202 com `job_id`; consulte o recurso da tarefa até `status` ser `complete` e então use `/download`. Tarefas e arquivos continuam disponíveis até serem removidos por `DELETE /v1/jobs/{id}`.

Para leitura em lote, envie de 1 a 100 arquivos e no máximo 100 MB somados. ZIPs podem conter até 100 itens; o limite total é 100 páginas e 100 MB depois da expansão. Cada página PDF é renderizada a 200 dpi para leitura. Formatos aceitos: JPG, PNG, PDF e ZIP. O trabalho continua página a página mesmo se um arquivo ou uma página falhar; cada ocorrência fica no relatório JSON. Arquivos individuais e página renderizada também precisam respeitar o limite de 40 megapixels. Leituras concluídas continuam em `needs_review` até conferência humana, conforme o fluxo normal.

## Banco de dados (PostgreSQL / Neon)

O serviço usa PostgreSQL como fonte de verdade. No Neon, crie o projeto/banco, copie a connection string do painel e configure `OMR_DATABASE_URL` (ou `DATABASE_URL`). O `.env` da raiz é carregado automaticamente; variáveis já exportadas no ambiente têm prioridade. `postgres://`, `postgresql://` e `postgresql+psycopg://` são aceitas e normalizadas para `postgresql://`; para hosts remotos, `sslmode=require` é adicionado quando ausente. A URL nunca deve ser commitada.

Na primeira inicialização, o serviço cria as tabelas `classes`, `students`, `exams`, `jobs`, `sheets` e `scans` no schema padrão (`public`) e aplica a retenção. Não há etapa manual de migração para um banco vazio. Dados de uma instalação SQLite antiga não são importados automaticamente.

Se o banco ficar indisponível, as rotas respondem `503` com `{ "error": { "code": "database_unavailable", ... } }`.

## Armazenamento e configuração

| Variável | Padrão | Descrição |
| --- | --- | --- |
| `OMR_API_KEY` | sem padrão | Obrigatória para endpoints protegidos. |
| `OMR_DATABASE_URL` | sem padrão | URL PostgreSQL (Neon). Alternativa: `DATABASE_URL`. Obrigatória para iniciar a API. |
| `OMR_DATA_DIR` | `data` | Diretório local para imagens de auditoria (`overlays/`) e arquivos gerados por lotes (`jobs/`). |
| `OMR_RETENTION_DAYS` | `30` | Remove leituras mais antigas na inicialização; `0` desativa a limpeza automática. |
| `OMR_HOST` | `127.0.0.1` | Endereço de escuta. Use `0.0.0.0` apenas para permitir acesso pela rede local. |
| `OMR_PORT` | `8000` | Porta HTTP/HTTPS. |
| `OMR_TLS_CERTFILE` | vazio | Certificado TLS; configure junto com a chave. |
| `OMR_TLS_KEYFILE` | vazio | Chave privada TLS; mantenha o arquivo protegido. |
| `OMR_TEST_DATABASE_URL` | sem padrão | Somente testes: URL de um PostgreSQL/Neon de teste; os testes da API criam um schema temporário e o removem. Alternativa: `DATABASE_URL_TEST`. |

Envios individuais maiores que 20 MB e imagens acima de 40 megapixels são rejeitados. O serviço aceita JPEG e PNG, corrige a orientação EXIF e detecta reenvio do mesmo arquivo ou uma segunda folha atribuída ao mesmo aluno na mesma avaliação. O hash fica salvo. O original não fica no servidor; a sobreposição retificada é armazenada e removida junto ao registro ou pela retenção. O QR de modelo contém o identificador da avaliação e do layout, sem dados pessoais. Nas folhas de lote, o QR também carrega um identificador aleatório da folha, sem nome ou chamada; esse identificador associa a leitura ao aluno cadastrado. Sem QR legível, a pessoa precisa confirmar o modelo na revisão manual; QR de outra avaliação/layout é recusado.

O TLS integrado serve para desenvolvimento em rede local. Use um certificado confiável pelo navegador e com nome/IP correspondente ao endereço usado no celular. Não exponha o servidor diretamente à internet: autenticação usa uma única chave compartilhada, sem contas, permissões por usuário ou limitação de tentativas.

## Estado conhecido

O resultado original de cada leitura é preservado no banco e a revisão grava uma versão corrigida. A sessão QR é volátil e expira em 10 minutos. A medida de nitidez na prévia é heurística e não substitui calibração; a qualidade registrada pelo leitor continua sem limites de rejeição calibrados em capturas reais. Os perfis de 12 folhas por A4 e de captura reduzida ainda precisam de validação em papel.
