# Binance Spot Testnet Bot

بوت تداول Spot (Long فقط) لـ **Binance Testnet** يركّز على حماية رأس المال، مع محاكي تاريخي يستخدم نفس كود الاستراتيجية والمخاطر.

> **الحالة:** الاختبار التاريخي (2024–2026، BTC/ETH) أظهر أن الاستراتيجية الحالية **خاسرة بعد التكاليف** — انظر `BACKTEST_RESULTS.md`.
> استخدمه كاختبار تشغيلي للتنفيذ والحماية فقط، لا كأداة ربح.

## الحماية
- مخاطرة ≤ 1% لكل صفقة (افتراضي 0.5%)، حد خسارة يومي 2% مع تسييل، تبريد 12 ساعة بعد 3 خسائر متتالية، Kill Switch عند تراجع 6%.
- `clientOrderId` حتمي + سجل SQLite قبل الإرسال؛ لا إعادة إرسال عمياء بعد انقطاع الشبكة؛ مطابقة للأوامر المجهولة.
- أمر `STOP_LOSS_LIMIT` على المنصة يحمي المركز حتى لو توقف البوت.
- `DRY_RUN=true` افتراضيًا، والكود يرفض العمل خارج Testnet.

## التشغيل
```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env          # مفاتيح Testnet فقط
python -m pytest -q tests     # 26 اختبارًا
python main.py                # البوت (DRY_RUN)
python main.py --status
python report.py --csv trades.csv
```

## الاختبار التاريخي
```bash
python -m backtest.fetch_history --symbols BTC/USDT,ETH/USDT --start 2024-01-01
python -m backtest.run_backtest --oos 0.3 --sweep
```

## الهيكل
`bot/` (البيانات، المؤشرات، الاستراتيجية، المخاطر، التنفيذ، التخزين، المحرك) · `backtest/` (التنزيل والمحاكاة والتقرير) · `tests/`.

لا تضع مفاتيح API في الكود أو المستودع. `.env` مستثنى في `.gitignore`.
