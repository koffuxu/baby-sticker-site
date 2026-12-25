#!/usr/bin/env python3
"""批量生成卡券：调站点 /api/admin/cards，输出卡号 + 兑换链接（?code= 预填）。

用法：
  python3 tools/gen_cards.py --sku roar_static --channel xhs --count 50
  python3 tools/gen_cards.py --sku newyear_gif --channel xianyu --count 20 --out cards.txt

SKU: roar_static（咆哮12张）/ danmu_static（弹幕12张）/ newyear_gif（新年8张GIF）
渠道分开记账：xhs / xianyu / taobao / test 等，生成后把卡号导入对应平台库存。
ADMIN_TOKEN 从 ../.secrets.local.json（600）读，不打印。
"""
import argparse, json, os, sys, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sku", required=True, choices=["roar_static", "danmu_static", "newyear_gif"])
    ap.add_argument("--channel", required=True)
    ap.add_argument("--count", type=int, default=10)
    ap.add_argument("--site", default=os.environ.get("BABY_STICKER_SITE", "https://kf-sticker.pages.dev"))
    ap.add_argument("--out", default=None, help="同时写到文件（每行：卡号<TAB>兑换链接）")
    args = ap.parse_args()

    secrets_path = os.path.join(HERE, "..", ".secrets.local.json")
    with open(secrets_path) as f:
        admin_token = json.load(f)["ADMIN_TOKEN"]

    req = urllib.request.Request(
        args.site.rstrip("/") + "/api/admin/cards",
        data=json.dumps({"sku": args.sku, "channel": args.channel, "count": args.count}).encode(),
        method="POST",
        headers={"Content-Type": "application/json",
                 # pages.dev 新子域名对非浏览器 UA 的 POST 会被机器人拦截挂起
                 "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                               "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36",
                 "Authorization": f"Bearer {admin_token}"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = json.loads(resp.read().decode())
    if not data.get("ok"):
        sys.exit(f"生成失败: {data}")
    lines = [f"{c}\t{args.site.rstrip('/')}/?code={c}" for c in data["codes"]]
    print("\n".join(lines))
    print(f"# sku={args.sku} channel={args.channel} count={len(lines)}", file=sys.stderr)
    if args.out:
        with open(args.out, "w") as f:
            f.write("\n".join(lines) + "\n")
        print(f"# written to {args.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
