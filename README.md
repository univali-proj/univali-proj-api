# UnivaliProjApi

API da Confitto utilizando padrão REST, usando FastAPI e PostgreSQL.

# Pré-Requisitos

- Python 3.14+
- uv (gerencia as dependências)
- PostgreSQL ou Docker

# Instalação

## Python

Você vai precisar do [Python](https://www.python.org/downloads/) instalado no sistema e do pip. Normalmente o pip já vem instalado com o Python, mas verifique com `python -m ensurepip --upgrade`.

Para trabalhar com python usando ambiente virtual, use `python -m venv .venv`. Navegar para o ambiente virtual depende do seu sistema operational:

- Windows: `.venv\Scripts\Activate.ps1` (Powershell) ou `.venv\Scripts\activate.bat` (CMD Prompt)
- Linux / macOS: `source .venv/bin/activate`

## UV

UV é o gerenciador de dependências usado. Você pode instalar com `python -m pip install uv`. Use `uv sync` para se certificar que tem as dependências do projeto.

Quando precisar adicionar uma nova dependência ao projeto, use `uv add` em vez do normalmente recomendado `pip install`. Isso garante que a dependência será adicionada ao `uv.lock` e `pyproject.toml`, para que todos tenham as mesmas dependências no projeto.

## PostgreSQL / Docker

Costuma ser preferível usar o Docker, para que todos tenham exatamente o mesmo Postgres instalado. Caso prefira não usar, você pode baixar o [Postgres manualmente](https://www.postgresql.org/download/).

Caso queira usar o Docker, o guia abaixo é para Windows.

Verifique primeiro que você já tem o Windows Subsystem for Linux (WSL). Abra o PowerShell como administrador e digite `wsl --version`.

Caso não tenha, digite `wsl --install`. Isso pode demorar um pouco, e vai exigir reiniciar o computador em algum ponto.

Após instalar o WSL, que normalmente também vai baixar o Ubuntu automaticamente, baixe o [Docker Desktop](https://www.docker.com/products/docker-desktop/?at_exp=DO112.A).

Para configurar o Postgres após abrir o Docker Desktop, primeiro garanta que seu `.env` e/ou `.env.local` possuem as variáveis necessárias:

```
DATABASE_URL="postgresql+psycopg://seu-usuario-aqui:sua-senha-aqui@localhost:5432/confitto-db"
POSTGRES_USER=seu-usuario-aqui
POSTGRES_PASSWORD=sua-senha-aqui
POSTGRES_DB=confitto-db
```

Em seguida, vá ao terminal do VSCode e digite `docker ps` para garantir que o terminal reconhece o comando, e em seguida `docker compose up -d`. O Postgres será configurado de acordo com suas variáveis de ambiente automaticamente.

Não se esqueça de usar `docker compose down` quando não estiver mais desenvolvendo, para que o Docker não fique consumindo CPU e memória desnecessariamente.

# Configurações de ambiente

Use o `.env.example` para criar seu próprio `.env` e `.env.local` conforme necessário. Eles já estão no `.gitignore`, então não serão enviados ao GitHub com commits.

Defina `APP_ENV=development` no desenvolvimento. Nesse ambiente, `.env.local`
sobrescreve `.env`; variáveis já exportadas no terminal têm prioridade sobre os
dois arquivos. Em produção e testes, as configurações não carregam esses arquivos.
Defina `APP_ENV=production` explicitamente no Vercel: `VERCEL_ENV` não substitui
`APP_ENV`, e, sem este último, a aplicação assume desenvolvimento.

O Docker Compose lê `.env` por padrão, mas não `.env.local`. Se as credenciais
locais estiverem no segundo arquivo, use
`docker compose --env-file .env --env-file .env.local up -d`.

## Stripe

Configure `STRIPE_SECRET_KEY` no ambiente com a chave secreta fornecida pelo
responsável pela conta Stripe. O valor em `.env.example` é apenas um marcador
e não permite chamadas à API. Sem uma chave, a aplicação ainda inicia, mas
as chamadas à Stripe falharão.

Na inicialização, a chave é configurada globalmente no SDK. Para usar a API,
importe `stripe` e chame, por exemplo, `stripe.Customer.create(...)`; não é
necessário criar um `StripeClient` para cada chamada. A chave é compartilhada
no processo, portanto todas as instâncias da aplicação nele usam a última
configuração aplicada.

O cadastro cria um cliente Stripe e associa seu identificador ao usuário. Se a
Stripe falhar, o cadastro não é concluído; sem uma chave válida, não é possível
cadastrar usuários. Execute as migrações antes de usar essa funcionalidade.
Uma falha no banco depois da criação do cliente, ou uma falha de comunicação
com resposta incerta da Stripe, pode deixar um cliente sem usuário associado
na Stripe. Essas falhas são registradas nos logs; quando o identificador do
cliente é conhecido, ele também é registrado.

Documentação da API: https://docs.stripe.com/api

### Webhook de pagamentos

Configure `STRIPE_WEBHOOK_SECRET` com o segredo de assinatura do endpoint Stripe
(`whsec_...`), diferente de `STRIPE_SECRET_KEY`, e aplique `alembic upgrade head`.
Cadastre `POST /api/v1/stripe/event` como destino de eventos no painel Stripe.
O endpoint não usa JWT: exige a assinatura `Stripe-Signature` sobre o corpo
original da requisição.

Os eventos `checkout.session.completed` e
`checkout.session.async_payment_succeeded` marcam o pedido como pago somente
quando a sessão está no modo `payment` e seu `payment_status` é `paid`.
O pedido pode ser encontrado pelo ID da sessão atual ou por uma tentativa
anterior registrada. O webhook não modifica `active` e registra o pagamento em
um `FinanceRecord`, junto com a atualização do pedido e o recibo do evento.
O valor é o `amount_total` da sessão assinada, em BRL, nunca a soma dos preços
atuais do catálogo.

Eventos duplicados e tipos sem handler retornam `200` sem corpo. O registro
mínimo do evento e a alteração do pedido são confirmados juntos, com proteção
contra entregas concorrentes. Não são armazenados payloads nem dados pessoais
na tabela de eventos.

Assinaturas e payloads inválidos retornam `400`; configuração ausente retorna
`503`. Uma sessão paga sem pedido associado retorna `404`, e o evento não é
registrado, permitindo reentrega após salvar a associação. Associações
conflitantes retornam `409`; falhas de banco retornam `500` e também permitem
reentrega. O processamento deve acontecer somente após persistir a sessão e sua
associação ao pedido.

O primeiro evento que confirma pagamento também grava `paid_at` com a data/hora
atual em UTC na mesma transação. Reentregas e outros eventos de sucesso não
sobrescrevem essa data. `paid_at` e `cancelled_at` são campos anuláveis; a migração
não inventa datas históricas para pedidos existentes.

O primeiro evento que confirma pagamento também atribui um UUID aleatório v4
ao pedido, na mesma transação. O campo `uuid` tem uma restrição de unicidade e
não muda em reentregas ou eventos posteriores. A migração atribui UUIDs aos
pedidos já pagos; pedidos não pagos permanecem com `uuid=null` até o pagamento.
As respostas de pedidos, incluindo cancelamento, expõem `uuid` como uma string
UUID ou `null`.

`GET /api/v1/admin/orders` aceita `filter=<uuid>` opcional para buscar um UUID
exato, mantendo os filtros de pedidos pagos e ativos e a paginação. `total`
reflete essa busca; a rota `/orders/count` continua sendo a contagem global de
pedidos pagos e ativos. UUIDs inexistentes retornam uma lista vazia; filtros
inválidos retornam `422`.

O UUID dificulta adivinhar referências, mas não substitui autenticação nem
verificação de propriedade. O registro de reembolso exige administrador.
Uma futura ação de reembolso solicitada pelo cliente deverá validar que ele é
dono do pedido; conhecer o UUID não autoriza o reembolso.

### Cancelamento de pedidos

- `POST /api/v1/orders/{order_id}/cancel`: exige usuário autenticado e ativo,
  dono do pedido. Pedidos inexistentes ou de outro usuário retornam `404`.
- `POST /api/v1/admin/orders/{order_id}/cancel`: exige administrador ativo e
  permite cancelar pedidos de qualquer usuário.

Não envie corpo na requisição. Ambas as rotas retornam `200` com `id`, `uuid`, `paid`,
`paid_at`, `cancelled_at` e `active`. As datas são ISO 8601 em UTC ou `null`.
O primeiro cancelamento grava a data/hora atual em `cancelled_at`; chamadas
repetidas preservam a data original.

O cancelamento é um registro local: não altera `active`, `paid` ou `paid_at`,
não expira sessões Stripe e não emite reembolsos. Pedidos pagos, não pagos,
ativos ou inativos podem ser cancelados. A listagem e a contagem administrativa
continuam considerando pedidos pagos e ativos, inclusive os cancelados.
Marcar um pedido como inativo é uma ação administrativa separada.

### Conclusão de pedidos

`DELETE /api/v1/admin/orders/{order_id}` exige administrador ativo e marca o
pedido como concluído ao definir `active=false`. O identificador no caminho é
o `id` numérico, não o UUID. Não envie corpo na requisição.

A resposta é `200` com `id`, `uuid`, `paid`, `paid_at`, `cancelled_at` e `active`.
O registro é preservado; nenhum dado de pagamento ou cancelamento é alterado.
Repetir a ação para um pedido já inativo retorna `200` novamente. Pedidos
inexistentes retornam `404`; falhas de banco retornam `500`.

Use esta ação após a conclusão administrativa do pedido, por exemplo após
entrega ou resolução de um reembolso. Ela não realiza reembolso na Stripe,
não expira sessões e não registra cancelamento. O pedido deixa a listagem e a
contagem de pedidos pagos e ativos, inclusive buscas por UUID nessa listagem.

### Registros financeiros

Um `FinanceRecord` contém um ID único, `checkout_order_id`, `amount` em centavos
BRL e `refund` (padrão `false`). O pagamento guarda internamente o ID da sessão
Stripe. Cada pedido permite no máximo um registro de pagamento e um de
reembolso, com restrição de unicidade no banco.

O registro de pagamento usa o `amount_total` da sessão Stripe paga. Eventos
duplicados ou distintos sobre a mesma sessão e o mesmo valor não criam outro
registro. Uma segunda sessão paga para o mesmo pedido, ou um valor conflitante,
retorna `409` e exige investigação; o histórico financeiro não é sobrescrito.
Valores ausentes, inválidos ou em outra moeda retornam `400` no webhook.

`POST /api/v1/admin/orders/{order_id}/refund` exige administrador ativo e
recebe `{"amount": 6000}`. O valor deve ser um inteiro positivo, em centavos,
não maior que o pagamento registrado. O pedido precisa ter `cancelled_at`
preenchido e um registro financeiro de pagamento.

A ação somente registra um reembolso já realizado externamente; não chama a
Stripe nem altera `paid`, `paid_at`, `active`, `cancelled_at` ou o UUID do pedido.
Retorna `201` com `id`, `checkout_order_id`, `checkout_order_uuid`, `amount` e
`refund=true`. O UUID é obtido do pedido e pode ser `null` em registros legados.
Só é permitido um reembolso por pedido, mesmo parcial: novas tentativas
retornam `409`, inclusive se repetirem o valor original.

`GET /api/v1/admin/finance-records` exige administrador ativo e lista pagamentos
e reembolsos por ID decrescente, incluindo pedidos cancelados ou concluídos.
Aceita `page` (padrão `1`, de `1` a `1000000`) e `page_size` (padrão `20`, de
`1` a `100`). Retorna `items`, `total`, `page` e `page_size`; cada item contém
`id`, `checkout_order_id`, `checkout_order_uuid`, `amount` e `refund`, sem o ID
interno da sessão Stripe. O UUID vem do pedido e pode ser `null`.
`total` conta todos os registros que correspondem aos filtros, não apenas a
página atual.

Os filtros opcionais `from` e `to` recebem datas `YYYY-MM-DD` inclusivas em UTC
e usam o `paid_at` do pedido tanto para pagamentos quanto para reembolsos, não
a data do reembolso. Pedidos sem `paid_at` aparecem sem filtro de data, mas são
excluídos quando um dos limites é informado. A data inicial posterior à final
retorna `422`. `filter` recebe o UUID exato do pedido. Os filtros podem ser
combinados; sem eles, todos os registros são listados.

`GET /api/v1/admin/finance-records/download` exige administrador ativo e retorna
um PDF para download com **todos** os registros correspondentes aos mesmos
filtros `from`, `to` e `filter`, sem paginação. O relatório mostra o e-mail do
cliente, a data de pagamento em UTC e o valor em reais com `+` para pagamentos
ou `-` para reembolsos, além dos totais de pagamentos, reembolsos e líquido
(pagamentos menos reembolsos). Quando ausente, a data é indicada como não
informada. O subtítulo mostra o período solicitado, usando `Início` ou `Presente`
para limites ausentes e `Todo o período` quando nenhum é fornecido.
O PDF é gerado localmente; o logo e o
modelo HTML fazem parte da aplicação, sem enviar os dados a serviços externos.
Datas inválidas, intervalo invertido ou UUID inválido retornam `422`.

Não existem rotas genéricas de criação, edição ou exclusão de
registros financeiros. A migração cria a tabela sem inventar registros para
pagamentos antigos. Pedidos já pagos sem registro financeiro não podem receber
um registro de reembolso por esta ação. Aplique `alembic upgrade head` antes
de processar novos pagamentos.

## Consulta de checkout do cliente

As rotas `GET /api/v1/cake-sizes`, `/cake-flavors`, `/cake-decorations` e
`/accompaniments` exigem usuário ativo autenticado e retornam somente itens
ativos, ordenados por ID crescente. Cada item contém `id`, `name`, `active` e
`price` em centavos BRL; para sabores, ou quando não existe preço local, o
preço é `null`. A listagem não garante que um item tenha preço utilizável.

`GET /api/v1/checkout` exige usuário ativo autenticado e retorna apenas seus
pedidos ativos, ordenados por ID decrescente. Inclui pedidos pagos, não pagos
e cancelados, bem como suas seleções originais, mesmo se os itens do catálogo
estiverem inativos. Cada pedido inclui status, UUID, data de pagamento e
cancelamento, tamanho, sabor, decoração e acompanhamento opcionais,
quantidade do acompanhamento, entrega e endereço; não inclui IDs Stripe.

Todas essas rotas aceitam `page` (padrão `1`, entre `1` e `1000000`) e
`page_size` (padrão `20`, entre `1` e `100`) e retornam `items`, `total`,
`page` e `page_size`. `total` considera os filtros antes da paginação.

`POST /api/v1/checkout` cria um pedido para o usuário autenticado. Informe
`cake_size_id` e `cake_flavor_id`; `cake_decoration_id`, `accompaniment_id`,
`accompaniment_quantity`, `delivery` e `address` são opcionais. Acompanhamento
e quantidade positiva devem ser informados juntos; entrega exige endereço não
nulo. As seleções devem estar ativas e os itens com preço devem ter um preço
local ativo. A ação não cria sessão Stripe.

`PUT /api/v1/checkout/{id}` atualiza parcialmente um pedido próprio, ativo,
não pago e não cancelado, sem sessão atual ou anterior. Campos omitidos não
mudam; decoração, acompanhamento e endereço aceitam `null` para remoção.
Ao remover acompanhamento, a quantidade também é removida se omitida. Novas
seleções precisam estar disponíveis; seleções existentes não são revalidadas.

`DELETE /api/v1/checkout/{id}` exclui permanentemente um pedido próprio não
pago, sem sessão atual ou anterior e sem registro financeiro. Pedidos pagos ou
com sessão não podem ser excluídos. O cancelamento continua em
`POST /api/v1/orders/{id}/cancel`, sem inativar o pedido nem efetuar reembolso.

### Sessão de pagamento

Configure `FRONTEND_URL` com a URL de retorno do carrinho e aplique
`alembic upgrade head`. O mesmo endereço é usado para sucesso e cancelamento;
em desenvolvimento local, o valor é `http://localhost:4200/user/cart`.

`POST /api/v1/checkout-session` exige usuário ativo autenticado e recebe
`{"checkout_order_id": 1}`. Retorna `200` com `{"url": "..."}`, para
redirecionar o cliente à Stripe. O pedido deve pertencer ao usuário, estar
ativo, não pago e não cancelado. O cliente Stripe e as seleções do catálogo
devem estar disponíveis; o total deve ser positivo. Os preços e quantidades
são obtidos do servidor, nunca da requisição.

Uma sessão aberta é reutilizada. Uma sessão expirada permite outra tentativa
com os preços ativos atuais; sessões concluídas com pagamento pendente bloqueiam
novas tentativas. O pagamento só é confirmado pelo webhook. Cancelar o pedido
localmente não expira uma sessão Stripe que já esteja aberta.

Uma reserva persistida e uma chave de idempotência protegem contra pagamentos
duplicados quando a resposta da Stripe ou a gravação no banco falham. Nesse
caso, edição e exclusão do pedido ficam bloqueadas; uma nova chamada tenta
recuperar a mesma sessão com os mesmos parâmetros. Após 23 horas sem resolução,
ou em caso de sessões conflitantes, a operação retorna `409` e exige
reconciliação manual com a Stripe antes de qualquer intervenção na reserva.
Não remova a reserva sem verificar se existe uma sessão ou pagamento associado.

## Painel administrativo

As rotas abaixo exigem autenticação com perfil de administrador e usam o
prefixo `/api/v1/admin`:

- `GET /orders/count`: quantidade de pedidos pagos e ativos.
- `GET /orders`: pedidos pagos e ativos, do mais recente para o mais antigo.
- `GET /finance-records`: pagamentos e reembolsos por ID decrescente, com
  paginação e sem filtrar pelo estado do pedido.
- `GET /finance-records/download`: PDF com todos os registros financeiros
  correspondentes aos filtros de data de pagamento e UUID.
- `DELETE /orders/{order_id}`: conclui o pedido, definindo `active=false` sem
  excluir o registro.
- `POST /orders/{order_id}/refund`: registra um único reembolso financeiro de
  pedido cancelado, sem realizar a transferência pela Stripe.
- `GET /cake-sizes`, `/cake-flavors`, `/cake-decorations` e `/accompaniments`:
  catálogo, incluindo itens ativos e inativos.
- `POST` nos quatro caminhos de catálogo: cria um item.
- `PUT` nos mesmos caminhos com `/{id}`: atualiza os campos informados;
  campos omitidos ou `null` são ignorados.

As listas aceitam `page` (padrão `1`) e `page_size` (padrão `20`, máximo
`100`) e retornam `items`, `total`, `page` e `page_size`. O sabor é local e
não tem preço: o campo `price` da resposta é `null`. Tamanhos, decorações e
acompanhamentos recebem `name` e `price` em centavos no `POST`; `active` é
opcional. No `PUT`, `name`, `price` e `active` são opcionais. Para sabores,
envie apenas `name` e, opcionalmente, `active`.

O cadastro dos itens com preço cria um Produto e um Preço na Stripe antes de
salvá-los no banco. Ao alterar um preço, a API cria um novo Preço na Stripe e
mantém apenas o atual no banco; o preço anterior não é arquivado ou excluído,
para não interferir em sessões existentes. O nome e o estado ativo do produto
também são sincronizados com a Stripe.

Falhas da Stripe impedem o salvamento local. Falhas de comunicação podem deixar
o resultado remoto incerto, e falhas ao confirmar a transação do banco podem
deixar diferenças entre o banco e a Stripe. Nesses casos, verifique os logs e o
catálogo antes de repetir a operação. No desenvolvimento local, operações que
exigem comunicação com a Stripe precisam de uma chave válida; sabores
continuam locais.

# Alembic

Para as migrações do banco de dados, usamos o Alembic. Certifique-se de usar `alembic upgrade head` para que seu banco esteja na versão mais recente. As migrações estão localizadas em `alembic/versions`.

Após aplicar as migrações, a inicialização da aplicação cria um administrador
ativo com ID `0`, nome `Admin` e sem cliente Stripe, caso ainda não exista um
usuário com esse ID. Para a primeira inicialização, defina `ADMIN_EMAIL` e
`ADMIN_PASSWORD` no ambiente da aplicação. Em desenvolvimento, eles podem ficar
no `.env.local`; em produção e testes, devem ser variáveis de ambiente. O e-mail
deve ser válido e a senha deve ter entre 6 e 128 caracteres; ela é armazenada
apenas como hash. Se o e-mail pertencer a outro usuário, a inicialização falha.
Se o ID `0` já existir, a conta não é modificada e as credenciais não são
necessárias. Alterar essas variáveis posteriormente não atualiza a conta criada.
A revisão antiga da migração é preservada para bancos existentes, mas não cria
mais usuários em bancos novos nem oferece downgrade automático.

Caso faça uma entidade do banco, como as que estão em `app/models`, e precise fazer uma migração do banco de dados, use `alembic revision --autogenerate -m "Mensagem em inglês sobre o que a migração faz"`.

# Servidor

Para inicializar o servidor, use `./scripts/dev.sh`. Caso não queira fazer migrações do alembic automaticamente, use `./scripts/dev.sh --no-migrate`. Isso vai inicializar o servidor pelo uvicorn em localhost na porta 8000.

O endereço dos endpoints, por padrão, começa com `/api/v1/`. Para um endpoint `/users`, por exemplo, estaria em `http://localhost:8000/api/v1/users`.

# Ruff

Ruff é um linter que faz correções com base em expressões idiomáticas do Python. Para ver as sugestões dadas, use `ruff check .` e, para implementar as sugestões dadas, use `ruff check --fix`. O linter já está configurado para olhar apenas o que está dentro da pasta `app/`.

## CORS

Configure `CORS_ORIGINS` no **backend**, com uma lista JSON das origens exatas
dos frontends autorizados. No desenvolvimento, use `.env.local`; no Vercel,
cadastre o valor nas variáveis de ambiente do projeto do backend:

```env
CORS_ORIGINS=["https://seu-projeto.vercel.app"]
```

Para desenvolvimento local, por exemplo:

```env
CORS_ORIGINS=["http://localhost:3000","http://localhost:4200"]
```

Inclua apenas as origens realmente utilizadas. Protocolo, domínio e porta fazem
parte da origem: `http://localhost:3000` difere de `http://127.0.0.1:3000`.
Não inclua caminhos nem barra final. No painel do Vercel, cole a lista JSON
diretamente, sem aspas adicionais envolvendo a lista inteira.

Se houver um domínio próprio, inclua-o também:

```env
CORS_ORIGINS=["https://seu-projeto.vercel.app","https://www.seudominio.com"]
```

A configuração atual em `app/main.py` já permite:

- **Métodos:** todos (`allow_methods=["*"]`), incluindo requisições com `POST`,
  `PUT`, `PATCH` e `DELETE`. O middleware responde automaticamente ao preflight
  `OPTIONS`; não é necessário criar uma rota para ele.
- **Cabeçalhos de requisição:** todos (`allow_headers=["*"]`), incluindo
  `Authorization` e `Content-Type`.
- **Credenciais:** habilitadas (`allow_credentials=True`). Para enviar cookies
  entre origens, o frontend também precisa usar `credentials: "include"` e os
  cookies precisam de atributos apropriados, como `SameSite=None; Secure`
  quando forem entre sites para HTTPS.

Não é necessário configurar variáveis adicionais para métodos ou cabeçalhos.
Essas opções estão no código, não nas variáveis de ambiente. Se quiser
restringi-las, altere o middleware. Cabeçalhos personalizados de **resposta**
que precisem ser lidos pelo JavaScript devem ser listados em `expose_headers`;
nenhum está configurado atualmente.

Use origens explícitas, não `["*"]`, especialmente com credenciais habilitadas.
Sem origens configuradas, o middleware não é instalado e chamadas entre origens
não recebem autorização CORS. CORS não substitui autenticação nem autorização;
permitir um método no middleware não cria endpoints nem libera seu acesso.

Deployments de Preview têm origens próprias. Cadastre explicitamente as origens
necessárias no ambiente correspondente ou use um domínio de preview estável;
não autorize genericamente todos os domínios `*.vercel.app`.

## Backend no Vercel

O Vercel [suporta FastAPI](https://vercel.com/docs/frameworks/backend/fastapi)
e reconhece a instância `app` exportada por `app/main.py`. Configure a raiz deste
repositório como a raiz do projeto do backend e utilize o preset FastAPI.
O runtime suporta Python 3.14, exigido pelo projeto. O script `scripts/dev.sh`
é apenas para desenvolvimento: não o utilize para iniciar o backend no Vercel.

Nas configurações do **projeto do backend**, cadastre:

| Variável | Valor em produção |
| --- | --- |
| `APP_ENV` | `production` |
| `DATABASE_URL` | URL de um PostgreSQL acessível pelo Vercel, com o driver `postgresql+psycopg://` e as opções TLS exigidas pelo provedor |
| `SECRET_KEY` | Segredo longo e aleatório, exclusivo do ambiente |
| `CORS_ORIGINS` | Lista JSON das origens HTTPS do frontend |
| `STRIPE_SECRET_KEY` | Chave secreta da Stripe, quando disponível |

`DEBUG` assume `false` em produção; não exporte `DEBUG=true` nesse ambiente.
As rotas `/docs`, `/redoc` e OpenAPI também ficam desabilitadas em produção.
Configure as variáveis separadamente para Production e Preview e faça um novo
deploy após alterá-las. Para Preview, use também `APP_ENV=production` e um banco
isolado, se disponível, evitando executar testes contra o banco de produção.

O Postgres do Docker local não é acessível por `localhost` no Vercel. Use um
provedor de Postgres hospedado e verifique limites de conexão; prefira a URL com
pooling fornecida pelo provedor para funções serverless quando compatível.
As variáveis `POSTGRES_USER`, `POSTGRES_PASSWORD` e `POSTGRES_DB` do exemplo
inicializam apenas o container local; no backend, a conexão usa `DATABASE_URL`.

Execute `alembic upgrade head` como uma etapa controlada de implantação, com as
variáveis do banco de destino configuradas. Não execute migrações em cada
requisição nem na inicialização de cada instância serverless. Verifique se a
implantação exige uma URL direta, sem pooling, para as migrações.