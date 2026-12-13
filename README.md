# MiUnlockServer

Versão para **VPS 24/7** do app Android MiUnlockApp: automatiza o pedido oficial de
permissão para desbloquear o bootloader Xiaomi (Mi Community), enviando-o na virada
do dia em Pequim, e avisa você no Telegram/Discord. Use só com a **sua própria conta**;
quem decide se concede a permissão é a Xiaomi.

## O que veio do app e o que não veio

| App Android | Aqui |
|---|---|
| Login Xiaomi (senha + código e-mail/SMS, QR) | ✅ `login` (terminal; QR em ASCII) |
| Token do Mi Community + renovação | ✅ renova sozinho pelo passToken (o app pedia novo login) |
| Medir RTT e calcular antecedência | ✅ `delay_ms: "auto"` |
| NTP + envio na meia-noite de Pequim | ✅ NTP, espera precisa, conexão TLS aquecida e reaproveitada |
| Status por token do aparelho (horas de espera) | ✅ opcional (`login --service unlock` + `token set`) |
| Proxy HTTP | ✅ `proxy` |
| Notificações | ✅ Telegram, Discord, webhook (o app usava notificação Android) |
| Configurar e acompanhar pelo celular | ➕ novo: **bot do Discord** (`bot`) com `/setup`, painel de status e canal de logs |
| **Desbloqueio via fastboot/OTG** | ❌ impossível numa VPS (não há USB). Faça num PC com o `fastboot` oficial depois que a permissão sair |
| Repetir todo dia sem ninguém | ➕ novo: `daemon` |

## Instalação (Ubuntu/Debian)

```bash
sudo apt install -y python3-venv chrony        # chrony = relógio do sistema sincronizado
sudo useradd -r -m -d /var/lib/miunlock miunlock
sudo git clone <seu-repo> /opt/miunlock-server  # ou copie esta pasta
cd /opt/miunlock-server && sudo python3 -m venv .venv && sudo .venv/bin/pip install -r requirements.txt
sudo chown -R miunlock: /opt/miunlock-server
```

Dica: o servidor da Xiaomi (`sgp-api.buy.mi.com`) fica em Singapura. Uma VPS em
Singapura/Hong Kong dá RTT baixo e muito mais precisão no milissegundo.

## Uso

```bash
export MIUNLOCK_HOME=/var/lib/miunlock     # onde ficam sessões (permissão 600) e logs
sudo -u miunlock -E .venv/bin/python -m miunlock_server login      # senha + código (e-mail ou SMS)
#   ou: login --qr   (escaneie o QR do terminal com o app Xiaomi)
sudo -u miunlock -E .venv/bin/python -m miunlock_server check      # RTT + status da conta
sudo -u miunlock -E .venv/bin/python -m miunlock_server run --dry-run --test-in 20   # ensaio: não envia nada
```

Rodar 24/7 (use `bot` para ter o Discord; `daemon` roda só o envio):

```bash
sudo cp deploy/miunlock.service /etc/systemd/system/
sudo systemctl enable --now miunlock && journalctl -fu miunlock
```

O daemon, a cada dia: renova a sessão → consulta o status → dorme até 10 min antes da
meia-noite de Pequim → renova, sincroniza NTP, mede o RTT → envia → confere o status real.
Se a Xiaomi bloquear até uma data, ele dorme até lá; se a conta tiver menos de 30 dias,
reavisa a cada 6 h; ao detectar a permissão, avisa e encerra (`stop_when_granted`).

Docker: `docker build -t miunlock . && docker run -d --restart unless-stopped -v miunlock:/data -e MIUNLOCK_DISCORD_BOT_TOKEN=… miunlock`
(o `login` pode ser feito pelo `/setup` do Discord ou antes, com `docker run -it -v miunlock:/data miunlock login`; para só o envio, sem Discord, use `… miunlock daemon`).

## Notificações (`$MIUNLOCK_HOME/config.json`, veja `config.example.json`)

Telegram (`token` + `chat_id`), `discord_webhook` ou `webhook_url` (recebe `{"text": ...}`).
Teste com `notify-test`. Também por variáveis `MIUNLOCK_TELEGRAM_TOKEN`, `MIUNLOCK_DISCORD_WEBHOOK`…

## Bot do Discord (setup, status e logs)

`python -m miunlock_server bot` sobe o bot **e** o envio automático no mesmo processo (é o que o
`deploy/miunlock.service` e o Docker já usam). Tudo aparece em embeds.

### 1. Criar o bot
1. [Discord Developer Portal](https://discord.com/developers/applications) → New Application → Bot → copie o **token**.
   Não precisa de nenhum Privileged Intent.
2. Convide o bot ao **seu servidor** com os escopos `bot` e `applications.commands` e as permissões:
   Ver canais, Enviar mensagens, Inserir links, Ler histórico, Gerenciar canais e Gerenciar cargos
   (o valor de `permissions` também é escrito no log quando o bot inicia).
3. Em `config.json` (ou por variáveis de ambiente):

```json
"user_timezone": "America/Fortaleza",
"discord_bot": { "token": "…", "guild_id": 123, "owner_id": 456 }
```

`MIUNLOCK_DISCORD_BOT_TOKEN`, `MIUNLOCK_DISCORD_GUILD_ID`, `MIUNLOCK_DISCORD_OWNER_ID`, `MIUNLOCK_TIMEZONE`.
`guild_id` pode ficar `0` se o bot estiver em um só servidor; `owner_id` em `0` usa o dono do aplicativo.

### 2. Usar
- `/setup` cria a categoria **MiUnlock Server** (só você e o bot enxergam) com `📊-status` e `📜-logs` e abre o
  assistente: **1.** login (senha → código do e-mail/SMS, se a Xiaomi pedir) · **2.** login unlock (opcional) ·
  **3.** token do aparelho (opcional) · **4.** concluir e iniciar.
- `📊-status`: um painel fixo, editado sozinho: autenticação, sessão salva/renovada, token do aparelho,
  status da conta, próximo envio, antecedência/RTT/NTP, tentativas (hoje e total) e os horários.
- `📜-logs`: um embed por evento (pedido enviado/não aceito, limite esgotado com a data de retorno, sessão renovada ou expirada…).
- Outros comandos (só o dono): `/status`, `/iniciar`, `/parar`, `/fuso`, `/sair`.
- Depois de reiniciar a VPS, se já existe sessão salva o envio volta sozinho.

> A senha digitada no formulário passa pelos servidores do Discord (não é salva nem logada por aqui). Se preferir,
> faça o login pelo terminal (`login`); o bot passa a usar a sessão salva do mesmo jeito.

### Fusos horários
O momento do envio é calculado em **tempo absoluto (UTC via NTP)** e na meia-noite de **Pequim (UTC+8 fixo)**,
então **não depende do fuso da VPS**: ela pode estar em qualquer país. O fuso da máquina é detectado e mostrado
no painel, junto com Pequim e o seu (`user_timezone`, padrão `America/Fortaleza` = GMT-3; troque com `/fuso`).

### Quando o pedido não é aceito
Se a Xiaomi responde "tente novamente depois de <data>", o daemon dorme até essa data (em vez de insistir a cada minuto) e o
log mostra o horário de retorno em Pequim, no seu fuso e no da VPS. Sem data, ele tenta de novo no próximo dia.

## Status com horas restantes (opcional)

O servidor de unlock só informa a espera obrigatória a quem manda o token do aparelho.
Num PC, com o telefone em fastboot: `fastboot getvar product` e `fastboot getvar token`. Depois:

```bash
python -m miunlock_server login --service unlock          # só senha+código; QR não funciona aqui
python -m miunlock_server token set --product CODENAME --value "<saída do fastboot>"
```

## Segurança

- `$MIUNLOCK_HOME` guarda sessões da sua conta: nunca publique nem commite.
- Senha e código nunca são salvos nem logados; tokens também não aparecem nos logs.
- Se usar proxy, o provedor enxerga metadados das conexões à Xiaomi.

## Testes

`pip install pytest && python -m pytest tests` — inclui os vetores de assinatura do app original.
