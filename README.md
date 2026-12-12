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

Rodar 24/7:

```bash
sudo cp deploy/miunlock.service /etc/systemd/system/
sudo systemctl enable --now miunlock && journalctl -fu miunlock
```

O daemon, a cada dia: renova a sessão → consulta o status → dorme até 10 min antes da
meia-noite de Pequim → renova, sincroniza NTP, mede o RTT → envia → confere o status real.
Se a Xiaomi bloquear até uma data, ele dorme até lá; se a conta tiver menos de 30 dias,
reavisa a cada 6 h; ao detectar a permissão, avisa e encerra (`stop_when_granted`).

Docker: `docker build -t miunlock . && docker run -d --restart unless-stopped -v miunlock:/data miunlock`
(faça o `login` antes com `docker run -it -v miunlock:/data miunlock login`).

## Notificações (`$MIUNLOCK_HOME/config.json`, veja `config.example.json`)

Telegram (`token` + `chat_id`), `discord_webhook` ou `webhook_url` (recebe `{"text": ...}`).
Teste com `notify-test`. Também por variáveis `MIUNLOCK_TELEGRAM_TOKEN`, `MIUNLOCK_DISCORD_WEBHOOK`…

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
