# LexIA Local — inteligência documental para empresas e advocacia

LexIA extrai evidências de documentos, confere citações literais e produz relatórios Word. A área de inteligência documental permite guardar arquivos por caso, identificar entidades, fazer perguntas e comparar documentos com fontes. O Compose usa Gemini como provedor principal na configuração de exemplo; outros provedores podem ser selecionados no `.env`. A interpretação exige revisão profissional.

Esta é a versão de desenvolvimento `0.2.0-alpha.1`. O [changelog](changelog.md) descreve os recursos entregues e o que ainda falta para completar a central de documentos.

## Índice

1. [Inventário](#inventário)
2. [Clone e Docker local](#clone-e-docker-local)
3. [API keys e privacidade](#api-keys-e-privacidade)
4. [Tutorial de uso](#tutorial-de-uso)
5. [Execução Python e testes](#execução-python-e-testes)
6. [Arquitetura e limites](#arquitetura-e-limites)
7. [Prompts jurídicos](#prompts-jurídicos)
8. [Biblioteca de referências](#biblioteca-de-referências)
9. [Inteligência documental](#inteligência-documental)

## Inventário

- Upload múltiplo: PDF, DOCX, XLSX, CSV, TXT, MD, imagens e áudios MP3, WAV, M4A, OGG, FLAC ou WebM. Limites de 100 arquivos, 30 MB por arquivo e 120 MB no total.
- Extração de PDF por página; OCR opcional para PDF escasso e imagens via Tesseract português/inglês. DOCX tem referência por trecho; CSV/XLSX incluem número de linha no texto extraído.
- Trechos identificados, hash SHA-256 do arquivo, citação literal validada, natureza classificada como documento, alegação ou inferência. Afirmações sem citação válida são descartadas.
- Inventário por documento e síntese consolidada: resumo, contexto, cronologia, alegações, fundamentos, pedidos, provas, decisões, prazos mencionados, contradições, riscos e providências de revisão.
- Relatório DOCX com fontes e anexo de evidências; JSON com resultados, cobertura, avisos e falhas.
- Casos persistentes, notas humanas rotuladas e busca lexical por evidência em `GET /api/cases/{id}/search?q=termo`. Anotações não se tornam fatos automaticamente.
- Inteligência documental por caso: originais persistidos, PostgreSQL com pgvector, segmentação por LangChain, embeddings Ollama ou Gemini, recuperação semântica, perguntas e comparação com citações validadas.
- Catálogo de fontes em `GET /api/legal-sources`: Planalto, STF e STJ, com categoria/território. Não confirma vigência nem indexa conteúdo.
- Biblioteca local de referências com upload, categorias, metadados, busca textual, download e exclusão. Os trechos recuperados podem orientar hipóteses do relatório, com IDs distintos das provas do caso.
- Acesso local sem login; provedor principal configurável entre Gemini, Ollama, Claude/Anthropic e OpenAI, com fallback opcional.
- API: `/api/health`, `/api/cases`, `/api/cases/{id}/notes`, `/api/cases/{id}/search`, `/api/legal-sources`, `/api/library`, `/api/library/search`, `/api/jobs`, `/api/jobs/{id}` e downloads.

## Clone e Docker local

Pré-requisitos: Git, Docker com Compose, memória para o modelo e internet inicial para imagens e modelo. Substitua a URL de clone pelo endereço real do repositório:

```bash
git clone https://github.com/SEU-USUARIO/lexia-analise-local-de-documentos.git
cd lexia-analise-local-de-documentos
cp .env.example .env
```

No PowerShell: `Copy-Item .env.example .env`. O arquivo deve ter **uma variável por linha, sem barras no fim**. Defina `POSTGRES_PASSWORD` e `GEMINI_API_KEY`. Você pode gerar a senha do banco com `-join ((1..4) | ForEach-Object { [guid]::NewGuid().ToString('N') })` no PowerShell. Não publique o `.env`; ele está no `.gitignore`.

`OLLAMA_MODEL` no `.env` define o modelo baixado e usado pela aplicação; o padrão é `qwen3.5:9b`. Se mudar, escolha um modelo compatível com saída JSON estruturada e com os recursos da máquina.

```bash
docker compose up -d --build
docker compose ps
```

Na primeira subida com Ollama como principal ou fallback, o serviço `ollama-pull` espera o Ollama iniciar, baixa `OLLAMA_MODEL` e termina. A LexIA só inicia após a etapa concluir. O primeiro download pode demorar minutos e requer internet. Acompanhe com `docker compose logs -f ollama-pull`. Se falhar por conexão ou espaço, corrija a causa e repita `docker compose up -d --build`. Para conferir o modelo: `docker compose exec ollama ollama list`.

Abra [http://127.0.0.1:8000](http://127.0.0.1:8000). Não há login. O Compose publica apenas no loopback. O padrão usa CPU; GPU requer configuração adicional do Docker. `docker compose down` mantém os volumes; `down -v` apaga dados e modelos.

Se a porta 8000 já estiver ocupada, defina `LEXIA_PORT=8001` no `.env` e acesse `http://127.0.0.1:8001`.

## API keys e privacidade

O `.env.example` usa Gemini como provedor principal. Para manter essa configuração, use estas linhas no `.env` (uma por linha):

```dotenv
LEXIA_PRIMARY_PROVIDER=gemini
LEXIA_ALLOW_CLOUD=true
GEMINI_API_KEY=cole_sua_chave_aqui
GEMINI_MODEL=gemini-2.5-flash
LEXIA_FALLBACK_PROVIDER=
```

Recrie o serviço com `docker compose up -d --build --force-recreate lexia`. Ao abrir a página, o status mostrará “gemini configurado”. Nesse modo, os trechos dos documentos são enviados ao Gemini para extração e síntese. O Compose pula o download do modelo Ollama quando ele não é principal nem fallback. Para usar Ollama se o Gemini falhar, defina `LEXIA_FALLBACK_PROVIDER=ollama`. Sem isso, a falha do Gemini é mostrada no job.

Para Ollama principal com fallback em nuvem, use `LEXIA_PRIMARY_PROVIDER=ollama`, `LEXIA_ALLOW_CLOUD=true`, `LEXIA_FALLBACK_PROVIDER=gemini` e `GEMINI_API_KEY`. Também é possível escolher `anthropic` ou `openai` como principal, usando a chave correspondente. Não exponha as chaves no Git ou na interface. A seleção de provedor precisa ser autorizada para documentos sigilosos e pode gerar custos no serviço externo.

## Tutorial de uso

Na interface, a coluna esquerda recebe arquivos para o caso selecionado, o painel central é a conversa e a coluna direita guarda referências pessoais da biblioteca jurídica. Ao criar ou selecionar um caso, o identificador fica na URL como `#caso=<id>` para permitir voltar ao mesmo espaço de trabalho.

1. Autentique-se em `http://127.0.0.1:8000`, confira o provedor exibido e, se usar Ollama, atualize a lista de modelos após o download.
2. Crie um caso pelo nome ou mantenha análise avulsa. O caso associa análises persistentes.
3. Em “Biblioteca jurídica”, clique em “Adicionar documentos” para cadastrar materiais de referência. Escolha a categoria e, se souber, informe origem, território e vigência. Esses arquivos ficam disponíveis para análises futuras e são separados dos autos.
4. Escolha os documentos do caso no bloco “Envie os autos”. Ative OCR para imagens e PDF digitalizado.
5. Inicie e acompanhe a análise; ao concluir, leia os avisos e baixe DOCX e JSON.
6. Confira cada citação e localização no original. O arquivo `exemplos/processo_FICTICIO_Contrato_Tecnologia.docx` serve para ensaio.
7. Consulte análises anteriores por `GET /api/jobs/ID` e evidências do caso por `GET /api/cases/ID/search?q=pagamento`. A interface cria casos; notas e busca estão na API.

## Execução Python e testes

Requer Python 3.11+, `uv`, Ollama local e Tesseract com `por`/`eng` para OCR.

```bash
uv sync
ollama pull qwen3.5:9b
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000
uv run pytest -q
```

O acesso pelo Compose fica restrito a `127.0.0.1`, sem senha de navegador. `LEXIA_DATA_DIR` define a pasta persistente (padrão `data/`). `OLLAMA_BASE_URL`, `OLLAMA_MODEL`, `OLLAMA_NUM_CTX` e `OLLAMA_NUM_PREDICT` configuram Ollama quando selecionado. `LEXIA_WHISPER_MODEL` escolhe o modelo local de transcrição (padrão `small`).

O modelo de embeddings local é configurado com `OLLAMA_EMBED_MODEL` (padrão `nomic-embed-text`) e baixado junto com o modelo de chat pelo Compose. A biblioteca armazena vetores por trecho e combina similaridade semântica com busca lexical; instalações sem suporte ao endpoint `/api/embed` continuam funcionando em modo lexical. A prévia da análise chega progressivamente pela rota SSE `/api/jobs/{id}/events`; o endpoint de status também expõe os últimos eventos. Para casos persistidos, notas humanas e pontos de síntese de até três análises anteriores entram no contexto como memória, claramente separados das provas atuais.

## Arquitetura e limites

`app/ingestion.py` extrai; `app/llm.py` chama os modelos; `app/pipeline.py` valida e sintetiza a análise jurídica; `app/intelligence.py` indexa e consulta documentos por caso; `app/report.py` gera o relatório jurídico; `app/storage.py` persiste casos e jobs; `app/library.py` mantém a biblioteca; `app/main.py` serve API e `app/static/`. `compose.yaml` cria FastAPI, Ollama e PostgreSQL com pgvector, com volumes `lexia_data`, `ollama_data` e `postgres_data`. A análise jurídica avulsa processa originais em memória; o novo acervo documental por caso mantém os originais em `lexia_data` e metadados, trechos e vetores em PostgreSQL. Um job jurídico interrompido por reinício não é retomado automaticamente.


O campo de escritório é metadado, sem isolamento multiempresa. A biblioteca é compartilhada por todos os casos desta instância. Não exponha o serviço publicamente. Proteja host, volumes e backups. A biblioteca jurídica mantém seu fallback lexical; a consulta por caso exige embeddings e PostgreSQL disponíveis.

O catálogo jurídico é apenas um diretório de fontes oficiais. A biblioteca oferece recuperação textual sobre os arquivos carregados pelo escritório; não existe corpus legislativo ou jurisprudencial nacional pré-carregado, cobertura nacional completa, atualização automática, verificação de vigência ou monitoramento de tribunais. Confira redação, vigência e território de normas na fonte oficial. O sistema não calcula prazos nem confirma andamento. Uma citação literal prova somente a presença do texto no trecho, não a veracidade da alegação. OCR pode errar. O relatório não deve ser usado como parecer ou peça sem revisão jurídica.

## Prompts jurídicos

Os prompts ficam em [`prompts/`](prompts/): [prompt mestre](prompts/PROMPT_MESTRE_ANALISE_JURIDICA.md), [estratégia](prompts/PROMPTS_ESTRATEGIA.md) e [assistente jurídico](prompts/PROMPT_ASSISTENTE_JURIDICO.md). Ao iniciar, `app/prompts.py` lê os quatro blocos de extração/síntese do prompt mestre, acrescenta o bloco “Instruções operacionais” da estratégia e carrega as instruções próprias do chat. Os esquemas efetivos da análise estão em `app/schemas.py`; o chat usa o esquema `GroundedAnswer` em `app/intelligence.py`.

Para alterar o comportamento, edite os blocos `text` desses arquivos e **reinicie a aplicação**. Com Docker, execute `docker compose up -d --build` para copiar os prompts atualizados à imagem. Não altere os marcadores `{filename}`, `{location}`, `{source_id}`, `{content}`, `{section_name}`, `{section_purpose}`, `{max_points}` e `{evidence_block}`: são campos obrigatórios do fluxo. O sistema interrompe a inicialização se um bloco ou marcador necessário estiver ausente. As propostas de versões futuras na estratégia são documentação e não ativam recursos por si só.

## Biblioteca de referências

Na interface, abra “Biblioteca jurídica” → “Adicionar documentos”. Escolha uma categoria: legislação, jurisprudência, doutrina, modelos/peças ou outras referências. Selecione arquivos PDF, DOCX, XLSX, CSV, TXT, MD ou imagens. O upload extrai texto e aplica OCR às imagens e páginas PDF com texto escasso. Material sem texto recuperável é recusado. Você pode pesquisar trechos, baixar o original e excluir um documento pela mesma área.

No volume `lexia_data`, cada referência fica em `/data/biblioteca/escritorio-local/<categoria>/<id>/` com `original.ext`, `metadata.json` e `index.json`. O nome enviado aparece nos metadados; o caminho físico usa ID gerado para evitar conflitos e travessia de diretórios. Limites por envio: 100 arquivos, 30 MB cada e 120 MB no total. A exclusão remove original e índice, mas relatórios já gerados preservam o trecho e os metadados que utilizaram.

Na análise, uma busca lexical nos títulos das evidências recupera até cinco trechos da biblioteca. O sistema os apresenta ao modelo apenas em seções jurídicas pertinentes, com IDs `R0001` etc. Pontos baseados somente em referências são marcados como hipótese para revisão. O Word inclui um anexo com os trechos recuperados; o JSON mantém os mesmos registros. O ID `E` designa evidência extraída dos autos; o ID `R` designa referência da biblioteca. A recuperação não verifica vigência, autoridade, território ou aplicabilidade. Origem, território e vigência são informações fornecidas pelo usuário e precisam de conferência.

## Inteligência documental

Crie ou selecione um caso, escolha arquivos na área de envio e clique em **Adicionar ao caso**. O sistema aceita até 100 arquivos por envio, 30 MB por arquivo e 120 MB no total. Ative a leitura de PDFs digitalizados e imagens quando necessário. Áudios são transcritos localmente; na primeira execução o modelo Whisper precisa ser baixado. A indexação salva o original, extrai texto por página ou localização, divide os trechos, gera embeddings e grava metadados e vetores no PostgreSQL com pgvector. Arquivos sem texto legível não são indexados. Confira a linha do tempo e clique em **Confirmar informações e analisar** antes de perguntar ao assistente.

A lista do caso mostra os arquivos e entidades encontradas. O reconhecimento determinístico cobre números de processo no padrão CNJ, CPF/CNPJ formatados, valores em reais e datas numéricas; nomes de pessoas e organizações são extraídos pelo modelo dos quatro primeiros trechos e aceitos apenas quando a citação contém literalmente o nome. Portanto o inventário de nomes pode ser incompleto. Esta extração adicional pode falhar sem impedir a indexação, com aviso no arquivo.

Escreva uma pergunta: a interface inclui automaticamente todos os documentos do caso. A busca combina similaridade semântica e correspondências literais; em casos com até 24 documentos, reserva ao menos um trecho recuperado por arquivo. Acima disso, usa uma amostra ranqueada. A resposta mostra quantos documentos forneceram trechos e citações, além dos nomes sem cobertura. Referências pertinentes da biblioteca entram separadamente nas perguntas comuns; não comprovam fatos do caso. Comparações exigem de 2 a 8 documentos e usam somente documentos do caso. O modelo recebe apenas os trechos recuperados, o prompt jurídico do assistente e até três trocas anteriores da mesma conversa como contexto linguístico. O histórico não é prova. O identificador da conversa ativa fica salvo nos dados do caso e o histórico de respostas no PostgreSQL; ambos sobrevivem ao reinício da aplicação e do navegador, desde que os volumes persistentes sejam preservados. O botão de nova conversa inicia outro histórico. Ao voltar ao caso, a interface recupera até 200 respostas da conversa ativa.

Perguntas diretas sobre o nome de um escritório, agência ou empresa mencionado na biblioteca priorizam essa referência e mostram sua origem. Um campo explícito como `Escritório fictício | Nome` pode ser extraído literalmente se o modelo não produzir uma identificação verificável. Isso identifica o conteúdo do material, não o representante de uma parte do caso.

Cada achado exibido precisa citar o ID de um trecho e copiar uma frase encontrada nele; achados com referência ou citação inválida são descartados. Se a resposta geral não cobrir os documentos pertinentes, o sistema pede ao modelo uma análise focada dos arquivos ainda sem citação. Pedidos amplos tentam cobrir todos os documentos recuperados. Se o modelo continuar sem produzir nenhum achado verificável, a consulta retorna um erro claro em vez de apresentar um excerto isolado como análise. Uma resposta com cobertura incompleta é marcada como parcial. Confira o original antes de usar o resultado. O relatório Word inclui achados, citações, localizações, lacunas e cobertura.

Rotas: `GET/POST /api/cases/{id}/documents`, `GET /api/cases/{id}/documents/{document_id}/download`, `DELETE /api/cases/{id}/documents/{document_id}`, `POST /api/cases/{id}/ask`, `POST /api/cases/{id}/compare`, `GET /api/cases/{id}/conversation`, `PUT /api/cases/{id}/conversation`, `GET /api/cases/{id}/answers`, `GET /api/cases/{id}/answers/{answer_id}` e `GET /api/cases/{id}/answers/{answer_id}/report`. Nas duas rotas de pergunta, envie JSON como `{"question":"Compare as cláusulas de pagamento", "document_ids":["ID1","ID2"], "model":"gemini-2.5-flash", "conversation_id":"UUID-da-conversa"}`. Para uma pergunta geral, `document_ids` pode ser omitido. O mesmo `conversation_id` mantém a continuidade dentro do caso; sem ele, cada pedido é independente. `PUT /conversation` recebe `{"conversation_id":"UUID-da-conversa"}` e registra qual histórico deve ser retomado. A API lista as 30 consultas mais recentes do caso ou até 200 da conversa informada em `?conversation_id=`. O acervo antigo e o relatório jurídico original continuam disponíveis.

`LEXIA_EMBED_PROVIDER` pode ser `ollama` ou `gemini`; vazio escolhe Gemini quando o provedor principal é Gemini, senão Ollama. Gemini usa `GEMINI_EMBED_MODEL=gemini-embedding-001` com 768 dimensões e exige `LEXIA_ALLOW_CLOUD=true` e `GEMINI_API_KEY`. Nesse modo, trechos e perguntas são enviados ao serviço externo. Ollama usa `OLLAMA_EMBED_MODEL`. Um caso não mistura vetores de modelos diferentes; após mudar a configuração, use a anterior para consultar o caso ou crie outro. A instalação Python fora do Compose precisa de `DATABASE_URL` apontando para PostgreSQL com pgvector. O banco não é exposto pelo Compose.

O sistema não faz verificação de vigência, autenticidade, assinatura, valor probatório, prazos processuais nem julgamento jurídico. OCR e extração de nomes podem errar. `down -v` elimina os volumes e os documentos persistidos.


## Melhorias de RAG e memória (revisão de escalabilidade)

Esta versão inclui recuperação híbrida para documentos de casos (pgvector + PostgreSQL Full Text Search em português + correspondência literal), fusão de rankings por Reciprocal Rank Fusion (RRF), índice HNSW, segmentação com relação pai/filho e eventos de memória persistente por conversa.

Consulte `docs/EVOLUCAO_RAG_MEMORIA_ESCALABILIDADE.md` para o que foi implementado, como aplicar a migração e as lacunas que permanecem.

**Privacidade por padrão:** o `.env.example` agora seleciona Ollama local e mantém provedores em nuvem desabilitados. Para ativar um provedor externo, configure explicitamente `LEXIA_ALLOW_CLOUD=true`, credenciais e política de tratamento de dados do escritório.

**Importante:** esta entrega ainda é uma aplicação local de instância única. Não habilite acesso público nem trate o sistema como SaaS multi-escritório antes de implementar autenticação individual, RBAC, isolamento por organização, fila persistente e testes de segurança.


## Atualização corretiva — chatbot, casos e documentos

Esta revisão corrige a inicialização do índice vetorial HNSW para colunas pgvector sem dimensão fixa, fixa o nome do projeto Docker Compose para reutilizar os volumes da instalação original e envia ao chatbot os IDs explícitos dos documentos do caso.

**Preservação dos dados:** mantenha o `.env` original. Na pasta do projeto, execute `docker compose down` e depois `docker compose up -d --build`. Não use `docker compose down -v` nem `docker volume prune`.

Se o caso de demonstração estiver ausente ou sem documentos, execute `python scripts/seed_demo_case.py` depois que os serviços estiverem saudáveis. O script apenas cria o caso fictício e adiciona arquivos faltantes; não exclui nem sobrescreve documentos.


## Refatoração documental e geração genérica

A versão atual separa busca direcionada de leitura integral em lotes, melhora a validação de citações por fonte, preserva evidências válidas mesmo quando outra citação do mesmo achado falha e adapta a geração ao tipo de documento e à tarefa solicitada. A ingestão inclui PDF, DOCX, PPTX, XLSX, CSV/TSV, texto, HTML, JSON, XML, EML, RTF e imagens com OCR.

Consulte `docs/REFATORACAO_COMPLETA_RAG_GERACAO_DOCUMENTAL.md` para arquitetura, limites, formatos suportados, cobertura, variáveis de configuração e atualização segura.

**Preservação:** não remova volumes nem substitua o `.env` existente. Esta atualização não exige apagar casos, documentos, histórico ou reindexar os chunks já armazenados.

Antes de atualizar, execute `powershell -ExecutionPolicy Bypass -File .\\scripts\\backup_lexia.ps1`. O script salva um dump PostgreSQL, os arquivos de `/data` e o `.env` em uma pasta local de backup. Proteja essa pasta porque contém credenciais.
