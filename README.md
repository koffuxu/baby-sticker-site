# 宝宝表情包定制 · 卡券自助生成站

买家下单自动收到卡券 → 打开网站输卡券（或点带 `?code=` 的链接）→ 上传宝宝照片 →
Mac Mini worker 调 Codex 一次生成整版表情图 → 程序切片（动图款套动效）→ 页面下载。
每卡限生成一次；照片/成品 72 小时自动删除；售后微信 keeepdance（页面底部）。

- 线上地址：https://kf-sticker.pages.dev （Cloudflare Pages 项目 `kf-sticker`，独立 D1 `kf-sticker-db`，不动 kf-redeem/星选桥接）
- 方案文档：`~/workspace/proactivity/baby-sticker-site-20261225/宝宝表情包自动发货网站-方案-20261225.md`

## 定价（改价只改一处）

`site/_worker.js` 顶部 `CONFIG.pricing`，改完跑 `python3 deploy.py`：

| SKU | 名称 | 售价 | 划线价 | 角标 | 交付 |
|---|---|---|---|---|---|
| `roar_static` | 宝宝咆哮风 | ¥6.9 | ¥9.9 | 新店特惠 | 12 张静态 PNG 240×240 |
| `danmu_static` | 宝宝弹幕风 | ¥6.9 | ¥9.9 | 新店特惠 | 12 张静态 PNG 240×240 |
| `newyear_gif` | 宝宝新年动图 | ¥9.9（新年特价） | ¥13.6 | 新年特价 | 8 张 GIF 240×240 <500KB |

价格只影响页面展示与上架文案，卡券按 SKU 核销，与价格无关；新年特价结束把
`newyear_gif.price` 改回 13.6、去掉 badge 即可。

## 架构

```
买家 ──卡券+照片──> Cloudflare Pages (_worker.js 单文件：前端 SPA + API)
                        │  D1 kf-sticker-db：cards / orders / files(BLOB)
                        ▲  worker 主动轮询 claim（出站请求，Bearer 鉴权）
                   Mac Mini worker/worker.py
                        · 下载照片 → codex exec 生成整版图（提示词模板按 SKU 写死）
                        · 切片补方 240×240 → 动图款套通用动效（呼吸缩放+浮动+金色闪光）
                        · 成品逐文件二进制上传 → finalize
```

- 文件存储：D1 BLOB（照片前端压缩 ≤~800KB、服务端上限 900KB；成品单文件 ≤700KB）。
  下载必须带卡号+订单 token，无公开可枚举 URL。订单完成即删照片；72 小时到期在
  查询/下载/claim 时机会性清理（删 blob、标 expired），无 cron。
- 提交幂等：前端本地生成 token 随提交发送并先存 localStorage，响应丢失后重试带同一
  token 返回原订单；无 token 的重复提交一律 409（每卡一次）。
- 失败处理：worker 失败上报后服务端自动重排队 1 次（attempts<2），再失败转
  `failed_manual`，买家页面只显示「需要人工处理」话术。人工兜底：看
  `GET /api/admin/stats` 的 failed_manual 列表，人工生成后用 worker token 调
  逐文件上传 + finalize 接口补单（见 worker.py 的 complete 逻辑）。
- claim 防卡单：processing 超 20 分钟可被其他 worker 重领；同 worker 重领自己的单
  不重复计 attempts（claim 响应丢失时重试安全）。

## 部署 / 更新

```bash
cd ~/workspace/baby-sticker-site
python3 deploy.py     # 建/复用 D1+Pages 项目、写绑定与 secret、部署 site/_worker.js
curl https://kf-sticker.pages.dev/health
```

密钥：`WORKER_TOKEN` / `ADMIN_TOKEN` 首次部署生成，存本目录 `.secrets.local.json`
（600，已 gitignore）+ Cloudflare secret，值不进代码/聊天/日志。轮换 = 删掉该文件
重跑 deploy.py，并同步更新 Mac Mini worker 的 token 文件。

## 生成卡券

```bash
python3 tools/gen_cards.py --sku roar_static  --channel xhs    --count 50
python3 tools/gen_cards.py --sku danmu_static --channel xianyu --count 50 --out cards.txt
python3 tools/gen_cards.py --sku newyear_gif  --channel xhs    --count 50
```

输出每行 `卡号<TAB>兑换链接(?code=预填)`，把卡号/链接导入对应平台库存自动发货。
渠道（xhs/xianyu/taobao/test）分开记账；卡券 90 天有效。
查库存与失败单：`GET /api/admin/stats`（Bearer ADMIN_TOKEN）。

## Mac Mini worker

前置：Python 3 + Pillow（`python3 -m pip install Pillow`）、`codex` 在 PATH、系统 curl。
把本目录 `worker/worker.py` 拷到 Mac Mini，并把 WORKER_TOKEN 写到
`~/.baby-sticker-worker-token`（600，从 `.secrets.local.json` 取值，不要经聊天传）。

```bash
# 常驻轮询（2026-12-25 KO 批准，已部署 Mac Mini：~/baby-sticker-worker/，LaunchAgent com.koffu.baby-sticker-worker，RunAtLoad+KeepAlive，日志 ~/baby-sticker-worker/worker.log，token ~/.baby-sticker-worker-token 600）
BABY_STICKER_SITE=https://kf-sticker.pages.dev \
BABY_STICKER_TOKEN_FILE=~/.baby-sticker-worker-token \
python3 worker.py

python3 worker.py --once            # 只处理一单
python3 worker.py --once --mock --mock-sheet ~/workspace/baby-sticker-test-output.png
                                    # Mock：不调 Codex，用样张走完切片/动效/回传
```

提示词模板与词表在 `worker.py` 的 `SKU_SPECS`（咆哮 12 词 / 弹幕 12 词 / 新年 8 词），
改词只改那里。动效为不挑脸型的通用动效（缩放+浮动+闪光），GIF 96 色量化、
超 500KB 自动减帧重试。

## 已知限制 / 风险

1. **真人宝宝照片未验证**：Codex 生成只实测过 AI 参考图。开卖前用一张真人宝宝照
   跑通真实模式一单；被拦则换引擎或半人工，网站骨架不变。
2. **pages.dev 新子域名机器人拦截**：非浏览器 UA 的 POST 会被挂起。买家在微信/
   小红书浏览器内不受影响；worker/gen_cards 已带浏览器 UA。绑自定义域名后此问题消失。
3. **worker 依赖 Mac Mini 在线 + Codex 额度**：离线时订单排队不丢，买家页显示排队；
   详情页时效承诺写「24 小时内」。当前无离线告警（TG 通知未接，二期）。
4. **无 OCR 质检**：整版图花字错字靠提示词约束+售后人工判断；质检二期再加。
5. **限频较弱**：卡号 12 位随机字母数字防猜，但接口无 IP 限频；量大后加 Cloudflare
   Rate Limiting 规则。
6. D1 BLOB 适合当前量级（单文件 <1MB、日几十单）；量级上去后迁 R2，接口不变。
7. 售后微信为个人号 keeepdance，页面只展示微信号可复制（无二维码图，待 KO 提供）。

## 验收记录（2026-12-25 凌晨）

- 部署：kf-sticker.pages.dev，/health 与首页 200，/api/config 返回三档定价
  （6.9/6.9/新年特价 9.9 划线 13.6）。
- E2E（mock worker）：静态款 12 张 PNG 240×240 全流程通（输卡→上传→生成→单张下载
  →zip 12 条目校验通过）；动图款 8 张 GIF 240×240、16 帧、最大 448KB <500KB，
  zip 8 条目通过。
- 安全校验：无效卡 404、worker 接口无 token 401、同卡二次提交 409、
  同 token 幂等重试返回原订单、无 token 查状态/下载 403。
- 测试卡渠道均为 test；另有数张早期超时重试产生的 test 卡留在库中（未用，无害）。
