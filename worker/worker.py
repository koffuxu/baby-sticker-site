#!/usr/bin/env python3
"""宝宝表情包生成 worker（跑在 Mac Mini，主动轮询网站拉任务）。

流程：claim 任务 -> 下载宝宝照片 -> codex exec 生成整版图 -> 程序切片补方 240x240
     -> 动图款套通用动效出 GIF -> 回传网站。失败上报，服务端自动重试 1 次后转人工。

用法：
  # 真实模式（常驻轮询）
  BABY_STICKER_SITE=https://kf-sticker.pages.dev \
  BABY_STICKER_TOKEN_FILE=~/.baby-sticker-worker-token \
  python3 worker.py

  # 只跑一单就退出
  python3 worker.py --once

  # Mock 模式：不调 Codex，用现成样张整版图走完切片/动效/回传（验收用）
  python3 worker.py --once --mock --mock-sheet ~/workspace/baby-sticker-test-output.png

依赖：Python 3 + Pillow（pip install Pillow）；真实模式另需 codex 在 PATH。
Token 只从环境变量 BABY_STICKER_WORKER_TOKEN 或 token 文件（600）读，绝不打印。
"""
import argparse, base64, io, json, math, os, shutil, subprocess, sys, tempfile, time
import urllib.request, urllib.error

from PIL import Image, ImageDraw

# ---------------- SKU 提示词模板（词表定版，改词只改这里） ----------------
SKU_SPECS = {
    "roar_static": {
        "count": 12, "cols": 3, "rows": 4, "kind": "png",
        "words": ["哈哈哈哈", "哭哭", "困困", "委屈", "气气", "亲亲",
                  "晚安", "开心", "夸我", "不听不听", "馋馋", "这合理吗"],
        "style": "夸张搞笑的咆哮风：表情幅度大、情绪拉满，每格配小装饰（泪滴、爱心、zzz、怒气符号、闪光等），"
                 "花字为粗黑手写体、描边醒目",
    },
    "danmu_static": {
        "count": 12, "cols": 3, "rows": 4, "kind": "png",
        "words": ["前方高能", "笑不活了", "我先笑为敬", "绝绝子", "破防了", "泪目",
                  "吃瓜围观", "点赞", "比心", "抱抱", "晚安啦", "哈哈哈哈哈"],
        "style": "弹幕评论风：每格像一条飘过的弹幕，花字为彩色粗体带白色描边，"
                 "表情配合弹幕语气（吃瓜、点赞、比心等动作感），背景纯白，可加少量彩色小符号",
    },
    "newyear_static": {
        "count": 12, "cols": 3, "rows": 4, "kind": "png",
        "words": ["恭喜发财", "红包拿来", "新年快乐", "2027来啦",
                  "福气满满", "平安喜乐", "喜气羊羊", "羊羊得意",
                  "万事如意", "年年有余", "大吉大利", "招财进宝"],
        "style": "新年喜庆风：金色粗花字带红描边，周围有烟花、红包、金币、福字、灯笼等新年元素，"
                 "孩子表情喜庆（大笑、眨眼、抱拳拜年、举红包、抱金元宝等）",
    },
    "newyear_gif": {
        "count": 8, "cols": 2, "rows": 4, "kind": "gif",
        "words": ["恭喜发财", "红包拿来", "新年快乐", "2027来啦",
                  "福气满满", "平安喜乐", "喜气羊羊", "羊羊得意"],
        "style": "新年喜庆风：金色粗花字带红描边，周围有烟花、红包、金币、福字等新年元素，"
                 "孩子表情喜庆（大笑、眨眼、抱拳拜年、举红包等）",
    },
}

PROMPT_TEMPLATE = """使用你的图片生成工具，基于附件照片中这个孩子的脸，生成一张微信表情包整版图，并保存为当前目录下的 output.png。

要求：
- {cols}列x{rows}行共{count}格，每格一个表情：同一个孩子的脸（保持五官、发型一致，只换表情和动作），大头贴抠图风格，纯白背景，脸部边缘有白色描边
- 风格：{style}
- {count}格的花字依次是：{words}。花字必须逐字准确，一个错字都不要
- 整版图为正方形，{count}格均匀排列，每格内容完整落在自己格子中央、四周至少留格子宽高十分之一的纯白边距，花字和装饰不许跨到相邻格子，花字底部距格子下边缘至少留一成空白、不许贴边，方便后续程序切片；不要画格子线
- 只生成这一张图，不要做其他任何事。生成完成后只回复：已保存 output.png，并说明图片尺寸
- 如果图片生成被拒绝或无法完成，如实回复拒绝的原始原因，不要改用其他方式绕过
"""


def build_prompt(sku):
    s = SKU_SPECS[sku]
    return PROMPT_TEMPLATE.format(cols=s["cols"], rows=s["rows"], count=s["count"],
                                  style=s["style"], words="、".join(s["words"]))


# ---------------- 切片 / 动效 ----------------
def _boundaries(sheet, parts, axis):
    """在等分位置附近找近白像素最少的行/列作分界，避免等分切掉贴边花字
    （2026-12-25 实测第一行花字底部被等分线截掉）。axis=0 横分界(y)，1 竖分界(x)。"""
    W, H = sheet.size
    total = H if axis == 0 else W
    gray = sheet.convert("L")
    px = gray.load()
    # 每行/列的非白像素数（抽样步进 2，够用且快）
    counts = []
    if axis == 0:
        for y in range(H):
            counts.append(sum(1 for x in range(0, W, 2) if px[x, y] < 248))
    else:
        for x in range(W):
            counts.append(sum(1 for y in range(0, H, 2) if px[x, y] < 248))
    bounds = [0]
    step = total / parts
    for k in range(1, parts):
        expect = int(k * step)
        win = int(step * 0.14)
        lo, hi = max(bounds[-1] + 10, expect - win), min(total - 10, expect + win)
        # 谷值优先，同分取离等分位置最近的
        best = min(range(lo, hi), key=lambda v: (counts[v], abs(v - expect)))
        bounds.append(best)
    bounds.append(total)
    return bounds


def slice_sheet(sheet, cols, rows, count):
    """整版图按宫格切分（分界找近白谷值），每格去白边后补正方形白底，输出 240x240。"""
    ys = _boundaries(sheet, rows, 0)
    xs = _boundaries(sheet, cols, 1)
    out = []
    for i in range(count):
        r, c = divmod(i, cols)
        cell = sheet.crop((xs[c], ys[r], xs[c + 1], ys[r + 1])).convert("RGB")
        # 去近白边距
        gray = cell.convert("L")
        mask = gray.point(lambda p: 255 if p < 248 else 0)
        bbox = mask.getbbox()
        if bbox:
            pad = 8
            bbox = (max(0, bbox[0] - pad), max(0, bbox[1] - pad),
                    min(cell.width, bbox[2] + pad), min(cell.height, bbox[3] + pad))
            cell = cell.crop(bbox)
        side = max(cell.width, cell.height)
        side = int(side * 1.06)
        canvas = Image.new("RGB", (side, side), "white")
        canvas.paste(cell, ((side - cell.width) // 2, (side - cell.height) // 2))
        out.append(canvas.resize((240, 240), Image.LANCZOS))
    return out


def animate_gif(img, frames=24, duration_ms=70):
    """通用动效：呼吸缩放 + 轻微上下浮动 + 金色闪光点，不挑脸型。输出 <500KB。"""
    sparkles = [(28, 34), (206, 26), (36, 196), (212, 188), (120, 18), (18, 112), (222, 108)]
    out_frames = []
    for i in range(frames):
        t = i / frames
        scale = 1.0 + 0.035 * math.sin(t * 2 * math.pi)
        dy = int(3 * math.sin(t * 2 * math.pi + 0.6))
        size = int(240 * scale)
        resized = img.resize((size, size), Image.LANCZOS)
        frame = Image.new("RGB", (240, 240), "white")
        frame.paste(resized, ((240 - size) // 2, (240 - size) // 2 + dy))
        d = ImageDraw.Draw(frame, "RGBA")
        for j, (x, y) in enumerate(sparkles):
            phase = (t + j / len(sparkles)) % 1.0
            alpha = int(230 * max(0.0, math.sin(phase * math.pi)))
            if alpha <= 10:
                continue
            r = 3 + 5 * math.sin(phase * math.pi)
            d.line([(x - r, y), (x + r, y)], fill=(245, 176, 65, alpha), width=3)
            d.line([(x, y - r), (x, y + r)], fill=(245, 176, 65, alpha), width=3)
            d.ellipse([x - 2, y - 2, x + 2, y + 2], fill=(255, 210, 90, alpha))
        out_frames.append(frame.quantize(colors=96, method=Image.MEDIANCUT))
    buf = io.BytesIO()
    out_frames[0].save(buf, format="GIF", save_all=True, append_images=out_frames[1:],
                       duration=duration_ms, loop=0, optimize=True)
    data = buf.getvalue()
    if len(data) >= 500 * 1024:  # 超限则减帧重试
        return animate_gif(img, frames=16, duration_ms=90)
    return data


def produce_files(sku, sheet_img):
    spec = SKU_SPECS[sku]
    # mock 样张是 3x4 宫格；动图款真实生成为 2x4。按图比例选宫格：
    # 若为动图款且整版图来自 mock（调用方传入 grid_override），在外层处理。
    cells = slice_sheet(sheet_img, spec["cols"], spec["rows"], spec["count"])
    files = []
    for i, cell in enumerate(cells):
        if spec["kind"] == "gif":
            data = animate_gif(cell)
            files.append({"name": f"sticker-{i+1:02d}.gif", "mime": "image/gif",
                          "data_base64": base64.b64encode(data).decode(), "_size": len(data)})
        else:
            buf = io.BytesIO(); cell.save(buf, format="PNG", optimize=True)
            data = buf.getvalue()
            files.append({"name": f"sticker-{i+1:02d}.png", "mime": "image/png",
                          "data_base64": base64.b64encode(data).decode(), "_size": len(data)})
    return files


# ---------------- 网站 API ----------------
class Site:
    def __init__(self, base, token):
        self.base = base.rstrip("/")
        self.token = token

    def _request(self, method, path, body=None, content_type="application/json",
                 extra_headers=None, timeout=120):
        """优先 curl（urllib 经某些代理会截断大响应），token 经 stdin 配置传入不进 argv。"""
        url = self.base + path
        if shutil.which("curl"):
            cfg = [f'url = "{url}"', f'request = "{method}"',
                   f'header = "Authorization: Bearer {self.token}"',
                   f'header = "User-Agent: {self._UA}"',
                   f'header = "Content-Type: {content_type}"']
            for k, v in (extra_headers or {}).items():
                cfg.append(f'header = "{k}: {v}"')
            tmp = None
            if body is not None:
                fd, tmp = tempfile.mkstemp(prefix="kf-worker-")
                with os.fdopen(fd, "wb") as f:
                    f.write(body)
                cfg.append(f'data-binary = "@{tmp}"')
            try:
                p = subprocess.run(["curl", "-sS", "-m", str(timeout), "-K", "-",
                                    "-w", "\n%{http_code}"],
                                   input="\n".join(cfg).encode(),
                                   capture_output=True, timeout=timeout + 10)
            finally:
                if tmp:
                    os.unlink(tmp)
            out, _, code = p.stdout.rpartition(b"\n")
            if p.returncode != 0 or not code.isdigit() or int(code) >= 400:
                raise RuntimeError(f"HTTP {code.decode(errors='replace')} {path}: "
                                   f"{out[:200]!r} {p.stderr[:200]!r}")
            return out
        req = urllib.request.Request(
            url, data=body, method=method,
            headers={"Content-Type": content_type, "User-Agent": self._UA,
                     "Authorization": f"Bearer {self.token}", **(extra_headers or {})})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()

    def post(self, path, payload, timeout=120, retries=3):
        body = json.dumps(payload).encode()
        last = None
        for i in range(retries):
            try:
                return json.loads(self._request("POST", path, body, timeout=timeout).decode())
            except Exception as e:  # claim 同 worker 可重领，complete 幂等覆盖，重试安全
                last = e
                if i < retries - 1:
                    time.sleep(3 * (i + 1))
        raise last

    _UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
           "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36")

    def get_binary(self, path, timeout=60, retries=3):
        last = None
        for i in range(retries):
            try:
                return self._request("GET", path, timeout=timeout)
            except Exception as e:
                last = e
                if i < retries - 1:
                    time.sleep(3 * (i + 1))
        raise last

    def claim(self, worker_id):
        return self.post("/api/worker/claim", {"worker_id": worker_id}).get("job")

    def complete(self, order_id, files):
        # 逐文件二进制上传（避免大 JSON 被中间层截断），再 finalize
        for i, f in enumerate(files):
            data = base64.b64decode(f["data_base64"])
            last = None
            for attempt in range(3):
                try:
                    self._request("POST", f"/api/worker/orders/{order_id}/files/{i}",
                                  body=data, content_type=f["mime"],
                                  extra_headers={"X-File-Name": f["name"]}, timeout=60)
                    last = None
                    break
                except Exception as e:
                    last = e
                    time.sleep(3 * (attempt + 1))
            if last:
                raise last
        return self.post("/api/worker/finalize", {"order_id": order_id, "count": len(files)})

    def fail(self, order_id, reason, final=False):
        return self.post("/api/worker/fail",
                         {"order_id": order_id, "reason": str(reason)[:400], "final": final})


# ---------------- TG 告警（转人工时通知 KO，token 文件 600，不打印） ----------------
def tg_alert(text):
    path = os.path.expanduser("~/.baby-sticker-tg-token")
    if not os.path.exists(path):
        print("[alert] no tg token file, skip", flush=True); return
    try:
        token = open(path).read().strip()
        chat = os.environ.get("BABY_STICKER_TG_CHAT", "5072764587")
        body = json.dumps({"chat_id": chat, "text": text}).encode()
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{token}/sendMessage", data=body,
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=15) as r:
            print(f"[alert] tg sent {r.status}", flush=True)
    except Exception as e:
        print(f"[alert] tg failed: {type(e).__name__}", flush=True)


# ---------------- Codex 生成 ----------------
def codex_generate(sku, photo_bytes, photo_type, workdir, timeout=240, log_path=None):
    ext = ".png" if "png" in (photo_type or "") else ".jpg"
    photo_path = os.path.join(workdir, "photo" + ext)
    with open(photo_path, "wb") as f:
        f.write(photo_bytes)
    prompt = build_prompt(sku)
    cmd = ["codex", "exec", "--skip-git-repo-check", "-s", "workspace-write",
           "-C", workdir, prompt, "-i", os.path.basename(photo_path)]
    logf = open(log_path, "ab") if log_path else subprocess.DEVNULL
    try:
        proc = subprocess.Popen(cmd, cwd=workdir, stdout=logf,
                                stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            try: proc.wait(timeout=10)
            except Exception: pass
            raise RuntimeError(f"codex 生成超时 {timeout}s（日志 {log_path}）")
    finally:
        if log_path: logf.close()
    out = os.path.join(workdir, "output.png")
    if not os.path.exists(out):
        tail = ""
        if log_path and os.path.exists(log_path):
            tail = open(log_path, "rb").read()[-1200:].decode("utf-8", "replace")
        raise RuntimeError(f"codex 未生成 output.png (exit={proc.returncode}): {tail}")
    return Image.open(out).convert("RGB")


def process_job(site, job, args):
    sku = job["sku"]
    if sku not in SKU_SPECS:
        site.fail(job["order_id"], f"unknown sku {sku}", final=True)
        return
    print(f"[job] {job['order_id']} sku={sku} attempt={job.get('attempts')}", flush=True)
    t0 = time.time()
    if args.mock:
        photo = site.get_binary(job["photo_path"])  # mock 也验照片下载通道
        print(f"[job] mock photo downloaded {len(photo)}B", flush=True)
        sheet = Image.open(os.path.expanduser(args.mock_sheet)).convert("RGB")
        if sku == "newyear_gif":
            # mock 样张为 3x4 宫格，取前 8 格验证切片+动效
            cells = slice_sheet(sheet, 3, 4, 8)
            files = []
            for i, cell in enumerate(cells):
                data = animate_gif(cell)
                files.append({"name": f"sticker-{i+1:02d}.gif", "mime": "image/gif",
                              "data_base64": base64.b64encode(data).decode(), "_size": len(data)})
        else:
            files = produce_files(sku, sheet)
    else:
        photo = site.get_binary(job["photo_path"])
        with tempfile.TemporaryDirectory(prefix="baby-sticker-") as td:
            log_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs")
            os.makedirs(log_dir, exist_ok=True)
            log_path = os.path.join(log_dir, f"{job['order_id']}-a{job.get('attempts')}.log")
            sheet = codex_generate(sku, photo, job.get("photo_type"), td,
                                   timeout=args.codex_timeout, log_path=log_path)
            files = produce_files(sku, sheet)
    sizes = [f["_size"] for f in files]
    print(f"[job] produced {len(files)} files sizes={sizes} in {time.time()-t0:.1f}s", flush=True)
    r = site.complete(job["order_id"], files)
    print(f"[job] complete -> {r}", flush=True)


def load_token(args):
    tok = os.environ.get("BABY_STICKER_WORKER_TOKEN", "").strip()
    if tok:
        return tok
    path = os.path.expanduser(args.token_file)
    if os.path.exists(path):
        with open(path) as f:
            return f.read().strip()
    # 本机开发兜底：读站点 .secrets.local.json（600）
    dev = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".secrets.local.json")
    if os.path.exists(dev):
        with open(dev) as f:
            return json.load(f)["WORKER_TOKEN"]
    sys.exit("找不到 worker token：设 BABY_STICKER_WORKER_TOKEN 或 --token-file")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--site", default=os.environ.get("BABY_STICKER_SITE", "https://kf-sticker.pages.dev"))
    ap.add_argument("--token-file", default=os.environ.get("BABY_STICKER_TOKEN_FILE", "~/.baby-sticker-worker-token"))
    ap.add_argument("--once", action="store_true", help="只处理一单（无任务也退出）")
    ap.add_argument("--interval", type=int, default=10, help="轮询间隔秒")
    ap.add_argument("--mock", action="store_true", help="不调 Codex，用样张整版图")
    ap.add_argument("--mock-sheet", default="~/workspace/baby-sticker-test-output.png")
    ap.add_argument("--codex-timeout", type=int, default=240)
    ap.add_argument("--worker-id", default=os.uname().nodename)
    args = ap.parse_args()

    site = Site(args.site, load_token(args))
    print(f"worker start site={args.site} mock={args.mock} once={args.once}", flush=True)
    while True:
        try:
            job = site.claim(args.worker_id)
        except Exception as e:
            print(f"[claim] error: {e}", flush=True)
            if args.once:
                raise
            time.sleep(args.interval); continue
        if not job:
            if args.once:
                print("no job"); return
            time.sleep(args.interval); continue
        try:
            process_job(site, job, args)
        except Exception as e:
            print(f"[job] FAILED {job['order_id']}: {e}", flush=True)
            try:
                r = site.fail(job["order_id"], e)
                print(f"[job] fail reported -> {r}", flush=True)
                if isinstance(r, dict) and r.get("status") == "failed_manual":
                    tg_alert(f"宝宝表情包订单转人工\n订单 {job['order_id']} sku={job.get('sku')}\n原因：{str(e)[:200]}\n日志在 Mac Mini ~/baby-sticker-worker/logs/")
            except Exception as e2:
                print(f"[job] fail report error: {e2}", flush=True)
        if args.once:
            return


if __name__ == "__main__":
    main()
