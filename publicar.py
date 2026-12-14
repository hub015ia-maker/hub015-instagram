"""Publica no Instagram os posts do dia (posts.json) pela API do Instagram (login do Instagram).

Roda no GitHub Actions. Variáveis: IG_TOKEN (segredo), IG_USER_ID, BASE_URL (GitHub Pages com a pasta docs/).
Uso:
  python publicar.py                 publica o que vence hoje (hora de Brasília) e ainda não saiu
  python publicar.py --peca C02      publica essa peça agora
  python publicar.py --peca C02 --teste   só cria os contêineres na Meta (valida tudo, não publica)
"""
import argparse, json, os, sys, time, urllib.error, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

API = "https://graph.facebook.com/v24.0"  # token de usuário do sistema (EAA...) do app "Hub 015 Publicador"
RAIZ = Path(__file__).resolve().parent
FEITOS = RAIZ / "publicados.json"


def chamar(metodo, caminho, **dados):
    dados["access_token"] = os.environ["IG_TOKEN"]
    corpo = urllib.parse.urlencode(dados).encode()
    url = f"{API}/{caminho}"
    if metodo == "GET":
        req = urllib.request.Request(f"{url}?{corpo.decode()}")
    else:
        req = urllib.request.Request(url, data=corpo, method="POST")
    for tentativa in range(5):
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            texto = e.read().decode()
            try:
                err = json.loads(texto).get("error", {})
            except ValueError:
                err = {}
            # limite de chamadas da Meta (#4, #17, #32, #613) é passageiro: espera e tenta de novo
            if tentativa < 4 and (err.get("is_transient") or err.get("code") in (4, 17, 32, 613)):
                print(f"Meta pediu pausa ({err.get('code')}); nova tentativa em 2 min.")
                time.sleep(120)
                continue
            raise SystemExit(f"Erro da Meta em {metodo} {caminho}: {e.code} {texto}")


def esperar_pronto(container, limite=600):
    # espera antes de perguntar: cada consulta gasta a cota de chamadas do app (limite #4 da Meta)
    inicio = time.time()
    while time.time() - inicio < limite:
        time.sleep(20)
        st = chamar("GET", container, fields="status_code,status")
        if st.get("status_code") == "FINISHED":
            return
        if st.get("status_code") in ("ERROR", "EXPIRED"):
            raise SystemExit(f"Contêiner {container} falhou: {st}")
    raise SystemExit(f"Contêiner {container} não ficou pronto em {limite}s")


def montar(ig, post, base):
    pasta = f"{base}/{post['peca']}"
    if post["tipo"] == "REELS":
        c = chamar("POST", f"{ig}/media", media_type="REELS", video_url=f"{pasta}/reel.mp4",
                   cover_url=f"{pasta}/capa.jpg", caption=post["legenda"], share_to_feed="true")["id"]
    else:
        filhos = []
        for a in post["arquivos"]:
            f = chamar("POST", f"{ig}/media", image_url=f"{pasta}/{a}", is_carousel_item="true")["id"]
            filhos.append(f)
        for f in filhos:
            esperar_pronto(f)
        c = chamar("POST", f"{ig}/media", media_type="CAROUSEL", children=",".join(filhos),
                   caption=post["legenda"])["id"]
    esperar_pronto(c)
    return c


def montar_story(ig, post, base):
    # A API não repassa o post para o Story (sem figurinha do post): sobe o vídeo do Reel ou a arte story.jpg.
    pasta = f"{base}/{post['peca']}"
    if post["tipo"] == "REELS":
        c = chamar("POST", f"{ig}/media", media_type="STORIES", video_url=f"{pasta}/reel.mp4")["id"]
    else:
        c = chamar("POST", f"{ig}/media", media_type="STORIES", image_url=f"{pasta}/story.jpg")["id"]
    esperar_pronto(c)
    return c


def salvar(feitos):
    FEITOS.write_text(json.dumps(feitos, ensure_ascii=False, indent=2), encoding="utf-8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--peca")
    ap.add_argument("--teste", action="store_true")
    ap.add_argument("--verificar", action="store_true", help="falha (código 1) se algum post vencido hoje ainda não saiu no feed")
    a = ap.parse_args()

    posts = json.loads((RAIZ / "posts.json").read_text(encoding="utf-8"))
    feitos = json.loads(FEITOS.read_text(encoding="utf-8")) if FEITOS.exists() else {}
    agora = datetime.now(timezone(timedelta(hours=-3)))  # Brasília, sem horário de verão desde 2019
    if a.peca:
        fila = [p for p in posts if p["peca"] == a.peca]
        if not fila:
            raise SystemExit(f"Peça {a.peca} não está no posts.json")
    else:
        hoje, hora = agora.strftime("%Y-%m-%d"), agora.strftime("%H:%M")
        fila = [p for p in posts if p["data"] == hoje and p["hora"] <= hora]
    if a.verificar:
        faltam = [p["peca"] for p in fila if p["peca"] not in feitos]
        if faltam:
            raise SystemExit(f"Post de hoje não saiu no feed: {', '.join(faltam)}")
        print("Posts de hoje conferidos: todos no feed.")
        return
    fila = [p for p in fila if a.teste or "story" not in feitos.get(p["peca"], {})]
    if not fila:
        print(f"{agora:%d/%m %H:%M}: nada para publicar agora.")
        return

    ig = chamar("GET", os.environ["IG_USER_ID"], fields="id,username")
    print(f"Conta: @{ig['username']}")
    base = os.environ["BASE_URL"].rstrip("/")
    erro = False
    for p in fila:
        if a.teste:
            c, s = montar(ig["id"], p, base), montar_story(ig["id"], p, base)
            print(f"TESTE ok: {p['peca']} feed {c} + story {s} montados na Meta, nada publicado.")
            continue
        if p["peca"] not in feitos:  # feed primeiro; se só o Story falhou antes, não repete o feed
            c = montar(ig["id"], p, base)
            try:
                mid = chamar("POST", f"{ig['id']}/media_publish", creation_id=c)["id"]
            except SystemExit:
                # a Meta às vezes devolve erro mas publica mesmo assim: se o contêiner consta como PUBLISHED, pega o post mais recente
                if chamar("GET", c, fields="status_code").get("status_code") != "PUBLISHED":
                    raise
                mid = chamar("GET", f"{ig['id']}/media", fields="id", limit="1")["data"][0]["id"]
            link = chamar("GET", mid, fields="permalink").get("permalink", "")
            feitos[p["peca"]] = {"em": agora.isoformat(timespec="minutes"), "id": mid, "link": link}
            salvar(feitos)
            print(f"PUBLICADO no feed: {p['peca']} {link}")
        try:
            s = montar_story(ig["id"], p, base)
            feitos[p["peca"]]["story"] = chamar("POST", f"{ig['id']}/media_publish", creation_id=s)["id"]
            salvar(feitos)
            print(f"PUBLICADO no Story: {p['peca']}")
        except SystemExit as e:
            erro = True
            print(f"Story de {p['peca']} falhou (o feed já saiu; a próxima rodada tenta de novo): {e}")
    if erro:
        return 1


if __name__ == "__main__":
    sys.exit(main())
