# LexIA — refatoração de RAG e geração documental

## Objetivo

A refatoração separa leitura documental, recuperação, geração e validação de evidências. O chatbot continua sendo uma interface para uma plataforma de inteligência documental voltada a escritórios de advocacia, mas não presume que todo arquivo seja uma peça processual.

A resposta é adaptada ao pedido e ao tipo aparente do conteúdo: contrato, petição, despacho, decisão, e-mail, planilha, apresentação, relatório, laudo, comprovante, tabela ou outro material textual.

## O que mudou

### 1. Dois modos explícitos de consulta

**Busca direcionada**

- Usa busca híbrida: pgvector, PostgreSQL Full Text Search em português e correspondência literal.
- Combina rankings por Reciprocal Rank Fusion (RRF).
- Limita a quantidade de trechos por documento para evitar que um único arquivo domine o contexto.
- Não força a citação de todos os documentos selecionados.
- Documentos sem citação não são automaticamente considerados não analisados ou irrelevantes.

**Leitura integral de documentos selecionados**

- Usada em pedidos como análise/resumo integral, leitura do conjunto documental e comparação.
- Recupera todos os chunks indexados de cada documento selecionado, sem depender do top-k semântico.
- Envia os trechos em lotes limitados por quantidade e tamanho.
- Se o LLM sinalizar truncamento, divide o lote novamente e tenta processar as partes menores.\n- Provedores locais e em nuvem repetem uma saída JSON inválida com instrução corretiva antes de falhar.
- Registra total de chunks, chunks processados, lotes, status e falhas por documento.
- Um documento sem achados pode estar integralmente processado; isso não é confundido com falha de leitura.

### 2. Validação de citações por evidência

- Normalização Unicode, acentos, pontuação e espaços para tolerar diferenças de formatação/OCR.
- A validação localiza a citação normalizada e devolve o trecho exato do documento original.
- Cada citação é validada individualmente.
- Se um achado contiver uma citação inválida e outra válida, a evidência válida é preservada.
- Um achado sem nenhuma fonte verificável é descartado.
- O validador não aceita IDs de fontes que não foram entregues ao modelo.
- Alegações de ausência exigem evidência textual explícita; ausência em um trecho não prova inexistência no documento inteiro.

### 3. Geração adaptada à tarefa e ao tipo documental

O roteador de intenção identifica tarefas como:

- Pergunta pontual.
- Resumo.
- Análise documental.
- Comparação.
- Cronologia.
- Extração de campos.
- Revisão de inconsistências.

O prompt de sistema orienta o modelo a adaptar a estrutura ao conteúdo real. Exemplos:

- Contratos: partes, objeto, cláusulas, obrigações, valores, condições e datas.
- Petições: fatos narrados, alegações, fundamentos, pedidos e provas.
- Decisões/despachos: comandos, destinatários, condições e prazos expressos.
- Planilhas: abas, linhas, colunas, valores e fórmulas presentes.
- E-mails/mensagens: participantes, datas, sequência e compromissos.
- Laudos/relatórios: metodologia, observações, resultados e conclusões do autor.

A estrutura de saída permite título, categoria, natureza, texto livre e fontes, sem impor um único formato jurídico.

### 4. Ingestão de formatos ampliada

Formatos suportados:

- PDF pesquisável e PDF com OCR opcional.
- DOCX.
- PPTX.
- XLSX.
- CSV e TSV.
- TXT, Markdown, LOG, YAML, YML, TOML, INI e SQL.
- HTML e HTM.
- JSON e XML.
- EML.
- RTF.
- PNG, JPG/JPEG e TIFF com OCR habilitado.

Limites atuais: 30 MB por arquivo, 120 MB por envio e 40 arquivos por envio. Formatos binários legados como DOC, XLS e PPT, além de MSG/ODT/ODS, ainda precisam ser convertidos ou receber parsers dedicados. Imagens, PDFs escaneados e elementos gráficos dependem de OCR; a extração deve ser conferida no original.

### 5. Cobertura e interface

A resposta agora distingue:

- Trechos recuperados.
- Trechos efetivamente enviados ao LLM.
- Documentos analisados.
- Documentos citados.
- Documentos não processados.
- Documentos processados sem achados com citação verificável.

A interface e o relatório DOCX mostram cobertura por documento e não exibem ausência de citação como sinônimo de análise incompleta.

### 6. Compatibilidade e preservação dos dados

Esta refatoração não apaga nem recria:

- Casos existentes.
- Documentos originais armazenados em `LEXIA_DATA_DIR`.
- Chunks e embeddings do PostgreSQL/pgvector.
- Histórico em `intelligence_answers`.
- Memória persistente em `intelligence_memory_events`.
- Biblioteca local.

Documentos de um mesmo caso podem manter versões diferentes de embeddings: a busca vetorial só compara vetores do mesmo provedor/modelo; documentos antigos continuam pesquisáveis por FTS e busca literal. A biblioteca aplica a mesma regra.\n\nA tabela de respostas continua em JSONB; novas respostas incluem campos adicionais (`document_coverage`, `analysis_scope`, contagem de chunks e erros), enquanto respostas antigas continuam disponíveis com o formato anterior.

A inicialização adiciona índices de apoio à leitura ordenada dos chunks e ao filtro de versão do modelo de embeddings. A migração `002_document_order_index.sql` é idempotente. Nenhuma reindexação é exigida apenas por esta refatoração.

## Configuração

O Compose encaminha estas variáveis para a API:

```env
LEXIA_MAX_ANALYSIS_CHUNKS=500
LEXIA_ANALYSIS_BATCH_CHUNKS=5
LEXIA_ANALYSIS_BATCH_CHARS=9500
```

- `LEXIA_MAX_ANALYSIS_CHUNKS`: teto total de chunks por consulta de leitura integral. Se ultrapassado, a resposta será marcada como parcial e mostrará quais documentos/trechos ficaram pendentes.
- `LEXIA_ANALYSIS_BATCH_CHUNKS`: máximo de chunks por lote.
- `LEXIA_ANALYSIS_BATCH_CHARS`: limite aproximado de caracteres por lote.

Aumentar os limites pode elevar tempo, uso de memória, VRAM e custo de provedores externos. A configuração padrão mantém o processamento em lotes pequenos para caber em modelos locais com contexto limitado.

## Atualização segura

1. Execute `powershell -ExecutionPolicy Bypass -File .\\scripts\\backup_lexia.ps1` para exportar PostgreSQL, `/data` e o `.env` para `backups\\<timestamp>`. Guarde o backup em local seguro.
2. Preserve o arquivo `.env` existente; não o substitua pelo `.env.example`.
3. Extraia o ZIP na pasta de trabalho do projeto.
4. Na pasta do projeto, execute `docker compose down`.
5. Execute `docker compose up -d --build`.
6. Verifique `docker compose ps` e `docker compose logs --tail=200 lexia`.

**Não execute `docker compose down -v`, `docker volume prune` ou remova volumes.** Isso pode apagar casos, documentos e histórico.

## Testes e limites de validação

A suíte automatizada cobre RRF, isolamento de consulta por documento, leitura integral em lotes, truncamento do LLM, validação de citações, memória, cobertura, OCR/PDF e formatos estruturados.

A suíte executou **61 testes automatizados aprovados** no ambiente de construção com substitutos de teste para `psycopg` e `langchain-text-splitters`, que não estavam instalados nesse ambiente. Os testes não substituem a validação de integração real com PostgreSQL/pgvector e Ollama. Docker, banco e modelo reais devem ser testados na máquina de implantação.

## Limitações deliberadas

- “Leitura integral” significa que todos os chunks indexados foram enviados ao fluxo de análise dentro dos limites configurados; não é garantia matemática de que o modelo identificará todo fato relevante.
- A validação confirma que a citação existe no texto original extraído, não que a interpretação esteja juridicamente correta nem que a alegação seja verdadeira.
- OCR pode cometer erros e não recupera necessariamente layout, assinatura, carimbo, gráfico ou manuscrito com precisão.
- A análise jurídica permanece assistiva e exige conferência profissional.
- Não foram introduzidos reranker cross-encoder, agentes autônomos, multi-tenancy, RBAC, storage S3 ou workers distribuídos nesta entrega.
