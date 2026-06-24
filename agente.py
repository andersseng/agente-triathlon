"""
Agente Triathlon — busca dados do Garmin Connect, treino do TrainingPeaks
via Gmail e gera mensagem motivacional com Claude. Envia tudo no Telegram.
"""

import os
import re
import json
import datetime
import imaplib
import email
from email.header import decode_header
from zoneinfo import ZoneInfo

import requests
import anthropic
import garminconnect

# ── Configuração ─────────────────────────────────────────────────────────────

GARMIN_EMAIL    = os.environ["GARMIN_EMAIL"]
GARMIN_PASSWORD = os.environ["GARMIN_PASSWORD"]

GMAIL_EMAIL    = os.environ["GMAIL_EMAIL"]
GMAIL_APP_PASS = os.environ["GMAIL_APP_PASSWORD"]  # App Password do Google

TELEGRAM_TOKEN   = os.environ["TELEGRAM_TOKEN"]
TELEGRAM_CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]

ANTHROPIC_API_KEY = os.environ["ANTHROPIC_API_KEY"]

BRASILIA = ZoneInfo("America/Sao_Paulo")


# ── Garmin Connect ────────────────────────────────────────────────────────────

def fetch_garmin_data() -> dict:
    """Retorna sono, HRV, Body Battery e FC em repouso de ontem."""
    client = garminconnect.Garmin(GARMIN_EMAIL, GARMIN_PASSWORD)
    client.login()

    today = datetime.date.today()
    yesterday = today - datetime.timedelta(days=1)
    date_str = yesterday.isoformat()

    data = {}

    # Sono
    try:
        sleep = client.get_sleep_data(date_str)
        summary = sleep.get("dailySleepDTO", {})
        total_sec = summary.get("sleepTimeSeconds", 0)
        data["sleep_hours"] = round(total_sec / 3600, 1)
        data["sleep_score"] = summary.get("sleepScores", {}).get("overall", {}).get("value")
        data["deep_sleep_min"] = round(summary.get("deepSleepSeconds", 0) / 60)
        data["rem_sleep_min"]  = round(summary.get("remSleepSeconds",  0) / 60)
    except Exception as e:
        data["sleep_error"] = str(e)

    # HRV
    try:
        hrv = client.get_hrv_data(date_str)
        summary_hrv = hrv.get("hrvSummary", {})
        data["hrv_weekly_avg"]  = summary_hrv.get("weeklyAvg")
        data["hrv_last_night"]  = summary_hrv.get("lastNight")
        data["hrv_status"]      = summary_hrv.get("status")
    except Exception as e:
        data["hrv_error"] = str(e)

    # Body Battery
    try:
        bb_list = client.get_body_battery(date_str, date_str)
        if bb_list:
            charged = bb_list[0].get("charged")
            drained = bb_list[0].get("drained")
            data["body_battery_charged"] = charged
            data["body_battery_drained"]  = drained
            data["body_battery_net"]      = (charged or 0) - (drained or 0)
    except Exception as e:
        data["body_battery_error"] = str(e)

    # FC em repouso
    try:
        stats = client.get_stats(date_str)
        data["resting_hr"] = stats.get("restingHeartRate")
    except Exception as e:
        data["resting_hr_error"] = str(e)

    return data


# ── Gmail → TrainingPeaks ─────────────────────────────────────────────────────

def fetch_training_peaks_workout() -> str:
    """
    Lê os últimos e-mails do TrainingPeaks recebidos nas últimas 24 h e
    extrai o treino do dia. Retorna texto do treino ou mensagem de aviso.
    """
    today = datetime.date.today()

    mail = imaplib.IMAP4_SSL("imap.gmail.com")
    mail.login(GMAIL_EMAIL, GMAIL_APP_PASS)
    mail.select("inbox")

    since = (today - datetime.timedelta(days=1)).strftime("%d-%b-%Y")
    _, ids = mail.search(None, f'(FROM "trainingpeaks.com" SINCE {since})')

    if not ids or not ids[0]:
        return "Nenhum treino do TrainingPeaks encontrado hoje."

    workouts = []
    for msg_id in ids[0].split()[-5:]:  # últimos 5 e-mails
        _, msg_data = mail.fetch(msg_id, "(RFC822)")
        msg = email.message_from_bytes(msg_data[0][1])

        subject_raw, encoding = decode_header(msg["Subject"])[0]
        subject = (
            subject_raw.decode(encoding or "utf-8")
            if isinstance(subject_raw, bytes)
            else subject_raw
        )

        body = ""
        if msg.is_multipart():
            for part in msg.walk():
                if part.get_content_type() == "text/plain":
                    body = part.get_payload(decode=True).decode("utf-8", errors="ignore")
                    break
        else:
            body = msg.get_payload(decode=True).decode("utf-8", errors="ignore")

        workouts.append(f"**{subject}**\n{body[:800]}")

    mail.logout()

    if not workouts:
        return "E-mails do TrainingPeaks encontrados, mas sem conteúdo legível."

    return "\n\n---\n\n".join(workouts)


# ── Claude: mensagem motivacional ─────────────────────────────────────────────

def generate_motivation(garmin: dict, workout: str) -> str:
    client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)

    garmin_summary = json.dumps(garmin, ensure_ascii=False, indent=2)

    prompt = f"""Você é um coach de triathlon experiente e motivador.
Com base nos dados de recuperação e no treino de hoje, escreva uma mensagem
motivacional CURTA (máx. 4 linhas) em português brasileiro, personalizada,
que prepare o atleta para o dia.

Dados de recuperação (ontem à noite):
{garmin_summary}

Treino de hoje:
{workout}

Seja direto, energético e específico. Não use clichês genéricos."""

    response = client.messages.create(
        model="claude-sonnet-4-6",
        max_tokens=300,
        messages=[{"role": "user", "content": prompt}],
    )
    return response.content[0].text.strip()


# ── Formatação da mensagem Telegram ──────────────────────────────────────────

def format_message(garmin: dict, workout: str, motivation: str) -> str:
    today = datetime.datetime.now(BRASILIA).strftime("%A, %d/%m/%Y")

    lines = [
        f"🏊🚴🏃 *Agente Triathlon — {today}*",
        "",
        "━━━━━━━━━━━━━━━━━━━━━",
        "🌙 *RECUPERAÇÃO (ontem)*",
        "━━━━━━━━━━━━━━━━━━━━━",
    ]

    # Sono
    if "sleep_hours" in garmin:
        score = f"  _(score: {garmin['sleep_score']})_" if garmin.get("sleep_score") else ""
        lines.append(f"😴 Sono: *{garmin['sleep_hours']}h*{score}")
        if garmin.get("deep_sleep_min"):
            lines.append(f"   Deep: {garmin['deep_sleep_min']} min  |  REM: {garmin.get('rem_sleep_min', '?')} min")
    elif "sleep_error" in garmin:
        lines.append(f"😴 Sono: indisponível")

    # HRV
    if "hrv_last_night" in garmin:
        status = garmin.get("hrv_status", "")
        lines.append(f"💓 HRV: *{garmin['hrv_last_night']} ms*  _(média: {garmin.get('hrv_weekly_avg', '?')} | {status})_")
    elif "hrv_error" in garmin:
        lines.append(f"💓 HRV: indisponível")

    # Body Battery
    if "body_battery_charged" in garmin:
        net = garmin.get("body_battery_net", 0)
        emoji = "🔋" if net >= 0 else "🪫"
        lines.append(
            f"{emoji} Body Battery: +{garmin['body_battery_charged']} / -{garmin['body_battery_drained']}  "
            f"_(líquido: {'+' if net >= 0 else ''}{net})_"
        )

    # FC repouso
    if garmin.get("resting_hr"):
        lines.append(f"❤️ FC repouso: *{garmin['resting_hr']} bpm*")

    lines += [
        "",
        "━━━━━━━━━━━━━━━━━━━━━",
        "📅 *TREINO DE HOJE*",
        "━━━━━━━━━━━━━━━━━━━━━",
        workout[:600] + ("…" if len(workout) > 600 else ""),
        "",
        "━━━━━━━━━━━━━━━━━━━━━",
        "⚡ *MENSAGEM DO DIA*",
        "━━━━━━━━━━━━━━━━━━━━━",
        motivation,
    ]

    return "\n".join(lines)


# ── Envio Telegram ────────────────────────────────────────────────────────────

def send_telegram(text: str) -> None:
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": text,
        "parse_mode": "Markdown",
    }
    resp = requests.post(url, json=payload, timeout=15)
    resp.raise_for_status()
    print("✅ Mensagem enviada no Telegram.")


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    print("🔄 Buscando dados do Garmin Connect…")
    garmin = fetch_garmin_data()
    print(f"   Garmin: {garmin}")

    print("🔄 Buscando treino no Gmail (TrainingPeaks)…")
    workout = fetch_training_peaks_workout()
    print(f"   Treino: {workout[:120]}…")

    print("🔄 Gerando mensagem motivacional com Claude…")
    motivation = generate_motivation(garmin, workout)
    print(f"   Motivação: {motivation}")

    message = format_message(garmin, workout, motivation)
    send_telegram(message)


if __name__ == "__main__":
    main()
