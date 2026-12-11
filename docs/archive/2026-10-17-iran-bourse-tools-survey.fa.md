# نقشه ابزارهای بورس ایران برای کد و هوش مصنوعی

> **بایگانی.** این یک برداشت یک‌روزه (۱۷ اکتبر ۲۰۲۶) از اکوسیستم ابزارهای بورس ایران است که به‌عنوان تحقیق زمینه نوشته شده. به‌روز نگه داشته نمی‌شود و جزو مستندات پروژه نیست؛ ستاره‌ها، تاریخ‌ها و ارزیابی‌ها مال همان روزند.

تاریخ بررسی: ۱۷ اکتبر ۲۰۲۶ (۲۵ مهر ۱۴۰۵)

روش کار: جستجوی وب و جستجوی مستقیم در GitHub (repo، topic، code). برای هر مخزن اصلی، README و آخرین زمان push را از GitHub API خواندم. هیچ‌کدام را نصب یا اجرا نکردم، پس ستون «کیفیت» برداشت من از README و فعالیت مخزن است، نه تست عملی.

ستاره‌ها و تاریخ‌ها مربوط به همین روز هستند. «push» یعنی آخرین فعالیت مخزن.

## هشدارهای مهم قبل از هر چیز

1. **IP ایران لازم است.** `cdn.tsetmc.com` درخواست از IP خارجی و VPN را اغلب رد می‌کند. README چند پروژه (bource-mcp، tsetmc-mcp، yfinance-ir) همین را می‌گوید. بیرون از ایران باید یک رله داخل ایران داشته باشید.
2. **همه این‌ها غیررسمی‌اند.** endpointهای TSETMC مستندسازی رسمی ندارند و هر لحظه ممکن است عوض شوند. هیچ SLA ای پشتشان نیست.
3. **API رسمی ثبت سفارش از کارگزاری‌ها پیدا نکردم.** جزئیات در بخش کارگزاری‌ها.
4. **بازار فقط شنبه تا چهارشنبه ۰۹:۰۰ تا ۱۲:۳۰ باز است.** خارج از این ساعت، داده زنده خالی برمی‌گردد و این باگ نیست.
5. **قیمت‌ها ریال هستند.**

---

## ۱. سرورهای MCP

در رجیستری رسمی کانکتورهای Claude هیچ MCP مرتبط با بورس ایران نبود. همه موارد زیر از GitHub هستند.

| ابزار | زبان / مجوز | آخرین push | وضعیت |
|---|---|---|---|
| [a-saeedia/bource-mcp](https://github.com/a-saeedia/bource-mcp) | Node ≥18، MIT | ۲۰۲۶-۰۹-۱۶ | **پیشنهاد اول.** فقط‌خواندنی (GET-only)، ابزارهای `market_status`، `search_symbol`، `get_quote`، `get_order_book`، `get_money_flow`، `get_price_history`، `get_market_watch`، `get_index_overview`. یک نشست لاگین‌شده به پورتال my.tsetmc.com هم دارد (کوکی رمزنگاری‌شده، همه درخواست‌های غیر GET در مرورگر مسدود). نقشه راه: آداپتر سامان و فید. مخزن جدید است (ایجاد: سپتامبر ۲۰۲۶) و ۱ ستاره دارد. |
| [solitraderbusiness/tsetmc-mcp](https://github.com/solitraderbusiness/tsetmc-mcp) | Python ≥3.11، MIT | ۲۰۲۶-۰۷-۰۴ | فقط‌خواندنی، ۱۰۷ تست، ابزارهای `screen`، `run_filter` (فیلتر سفارشی به زبان ساده یا فیلتر TSETMC)، `get_money_flow`، صف خرید/فروش ۵ سطحی، CSV برای دریافت‌های بزرگ. یک commit ظاهراً (ایجاد و push با ۸ دقیقه فاصله). |
| [mohammad-k13/Codal-MCP](https://github.com/mohammad-k13/Codal-MCP) | TypeScript + Bun، بدون مجوز | ۲۰۲۶-۰۷-۲۶ | اطلاعیه‌های کدال از طریق **BrsApi** (کلید `BRS_API_KEY` لازم). دانلود PDF، استخراج متن، استخراج EPS و سود خالص، مقایسه با گزارش قبلی، ارسال به تلگرام. تحلیل‌ها heuristic هستند. فقط Streamable HTTP. |
| [AMohammadzadeh/mcp-tse](https://github.com/AMohammadzadeh/mcp-tse) | Python (uv)، MIT | ۲۰۲۵-۰۷-۱۱ | ساده: جستجو، آخرین اطلاعات معاملاتی، تاریخچه. ظاهراً رها شده. |

یادداشت: Glama این MCPها را فهرست کرده، ولی در Smithery، mcp.so و PulseMCP چیزی از جستجو درنیامد (جستجوی من آن سایت‌ها را برنگرداند، نه اینکه مطمئن باشم نیستند).

## ۲. Skill ها و مرجع‌های مخصوص ایجنت

در فهرست skill های خود شما چیزی مرتبط با بورس ایران نیست. این‌ها از GitHub هستند:

| ابزار | محتوا |
|---|---|
| [miladaghdak/algotik-tse-skill](https://github.com/miladaghdak/algotik-tse-skill) | skill برای پکیج `algotik-tse` v1.8.0. هر ۱۶۷ نام export شده مستند شده، snippet ها با امضای واقعی اعتبارسنجی شده، ۱۲ اسکریپت اجرایی، گزارش AUDIT. نصب: symlink به `~/.claude/skills/`. مجوز در GitHub مشخص نیست (NOASSERTION). push: ۲۰۲۶-۰۹-۲۷. |
| [amirziveh/tsetmc-skill](https://github.com/amirziveh/tsetmc-skill) | مرجع reverse-engineered با بیش از ۵۰ endpoint در سه سطح API، کلاینت پایتون بدون وابستگی، hook برای Claude Code و Cursor و Copilot و Windsurf و OpenCode و Hermes. push: ۲۰۲۶-۰۹-۰۹. مجوز در API نیامد (README می‌گوید MIT). |
| [BabakEslami/tse-market-data](https://github.com/BabakEslami/tse-market-data) | مرجع فارسی حدود ۵۶ endpoint آزمایش‌شده `cdn.tsetmc.com` به‌علاوه gateway ی `webgw.tse.ir` (کلید نماد = ISIN کامل، دیده‌بان کامل، order book سطح ۱). اسکریپت پایش زنده‌بودن endpoint ها. MIT. push: ۲۰۲۶-۰۷-۱۵. مناسب دادن به ایجنت به‌عنوان context. |

## ۳. کتابخانه‌های Python

| کتابخانه | ستاره | آخرین push | مجوز | نکته |
|---|---|---|---|---|
| [algotik_tse](https://github.com/mohsenalipour/algotik_tse) (`pip install algotik-tse`) | ۲۰ | ۲۰۲۶-۱۰-۱۲ | نامشخص | **جامع‌ترین.** TSETMC، فرابورس، بورس انرژی، بورس کالا، TGJU (۸۷ سری)، اوراق (اراد، گام، اخزا)، اختیار، صندوق، تاریخ شمسی، قدرت خریدار، معاملات ریز، تحلیل نقدشوندگی. ۵۰۱ تست آفلاین و ۱۱۸ آنلاین طبق گزارش skill بالا. |
| [oxtapus](https://github.com/yghaderi/oxtapus) | ۳۰ | ۲۰۲۶-۱۰-۱۳ | MIT | مبتنی بر Polars، تایپ‌شده، TSETMC + TGJU + رهاورد۳۶۵. نسخه 1.x معماری تازه. |
| [yfinance-ir](https://github.com/Fazel94/yfinance-ir) | ۲ | ۲۰۲۶-۱۰-۱۱ | MIT | رابط شبیه yfinance (`Ticker("فولاد").history()`)، صورت‌های مالی کدال، TGJU، تورم مرکز آمار، کریپتو. **روی PyPI نیست**، از tag گیت نصب می‌شود. جدید است. |
| [5j9/tsetmc](https://github.com/5j9/tsetmc) | ۳۶ | ۲۰۲۶-۰۸-۱۱ | GPL-3.0 | async، Polars، نیاز به Python 3.13. |
| [5j9/fipiran](https://github.com/5j9/fipiran) | ۱۱ | ۲۰۲۶-۰۸-۳۰ | GPL-3.0 | async، ماژول‌های funds، symbols، codal. نسخه PyPI (0.23.0) از ژانویه ۲۰۲۵ است و ناقص اعلام شده. |
| [tehran-stocks](https://github.com/ghodsizadeh/tehran-stocks) | ۴۶۶ | ۲۰۲۶-۰۴-۲۱ | MIT | پرستاره‌ترین. قیمت تاریخی، ذخیره آفلاین. ساده برای شروع. |
| [pytse-client](https://github.com/Glyphack/pytse-client) | ۳۱۵ | ۲۰۲۵-۰۳-۱۵ | GPL-3.0 | محبوب، ولی یک سال و نیم بدون push. قبل از استفاده تست کنید که با endpoint های فعلی کار می‌کند. |
| [finpy-tse](https://github.com/ARahimiQuant/finpy-tse) | ۱۰۰ | ۲۰۲۴-۰۴-۲۴ | BSD-3 | قدیمی. |
| [mahs4d/tsetmc-api](https://github.com/mahs4d/tsetmc-api) | ۶۵ | ۲۰۲۳-۱۰-۱۷ | MIT | رها شده (PyPI هم «غیرفعال» ارزیابی شده). |
| [tse-option](https://github.com/sm-sokout/tse-option) | ۳۰ | ۲۰۲۶-۱۰-۰۸ | MIT | اطلاعات اختیار معامله بورس و فرابورس. |
| [tse-index](https://github.com/alised/tse-index)، [pytse-filter](https://github.com/farhad-mohammadi/pytse-filter)، [tfinance](https://github.com/sdqri/tfinance) | کم | ۲۰۲۳ تا ۲۰۲۵ | | تخصصی یا قدیمی. |

## ۴. کتابخانه‌های JavaScript / TypeScript

| کتابخانه | ستاره | آخرین push | نکته |
|---|---|---|---|
| [tsetmc-client](https://github.com/shahradelahi/tsetmc-client) (`npm i tsetmc-client`) | ۱۶۵ | ۲۰۲۶-۱۰-۱۳ | TypeScript، MIT. فعال‌ترین گزینه JS. |
| [tse-client](https://github.com/m-ahmadi/tse-client) | ۴۱ | ۲۰۲۵-۰۴-۱۱ | مرورگر، Node و CLI. نسخه 2.27.6. |
| [koohestani/exchange-bourse_tehran](https://github.com/koohestani/exchange-bourse_tehran) | ۲۱ | ۲۰۲۶-۰۸-۳۱ | دریافت و فیلتر اطلاعات لحظه‌ای. |

## ۵. کدال و صورت‌های مالی

- [codalpy](https://github.com/yghaderi/codalpy) (MIT، push ۲۰۲۵-۰۹): داده‌های کدال پالایش‌شده.
- [codal-tsetmc](https://github.com/mohsenebrahimyir/codal-tsetmc) (MIT، push ۲۰۲۵-۰۹): ذخیره داده شرکت‌ها و سهام.
- [mohapak/codal_scraper](https://github.com/mohapak/codal_scraper): هیئت مدیره از کدال. جدید (۲۰۲۶-۱۰).
- Codal-MCP (بالا) و ماژول کدال در BrsApi و fipiran.
- نکته: یک گزارش در GitHub می‌گوید در یک سرور ایرانی کدال قابل دسترسی بود ولی TSETMC نبود. وضعیت دسترسی به این دو سایت مستقل است و باید جداگانه تست کنید.

## ۶. APIها و منابع داده

| منبع | نوع | یادداشت |
|---|---|---|
| [BrsApi](https://brsapi.ir/) | وب‌سرویس واسط | کلید رایگان با فرم. ماژول‌های نماد، شاخص، کندل، ریزمعاملات، سهامداران، اختیار، کدال. داده را از TSETMC می‌گیرد. مستندات حدود ۶ ماه قدیمی بود، پارامترها را از سایت بازبینی کنید. شرایط استفاده و تعرفه را نتوانستم تأیید کنم. |
| [API.ir](https://www.api.ir/) | واسط پولی | وب‌سرویس بورس و فرابورس با access_token. یک نظر قدیمی روی صفحه می‌گوید اشتراک از مسیر کارگزاری بود. |
| [apiview.ir](https://apiview.ir/) | واسط | نیاز به اشتراک. جزئیاتش را بررسی نکردم. |
| `cdn.tsetmc.com/api/...` | غیررسمی | حدود ۵۶ endpoint، کلید InsCode. مرجع در tse-market-data. |
| `webgw.tse.ir/InstrumentProvider/api/v1/...` | gateway سایت tse.ir | کلید ISIN. |
| [tgju-api](https://github.com/BlackIQ/tgju-api) | FastAPI | دلار، طلا، سکه از tgju (۳۲ ستاره، push ۲۰۲۶-۱۰-۱۶). |
| [iran-market.github.io](https://github.com/iran-market/iran-market.github.io) | API رایگان | دلار، طلا، سکه، تتر. جدید. |
| سهامیاب | Lightstreamer | [کلاینت](https://github.com/alireza-heidarii/Lightstreamer-Python-Client-To-Fetch-Sahamyab-Tweets) (۲۰۲۳). دسترسی فعلی را بررسی نکردم. |

**چیزی که پیدا نکردم:** API رسمی داده زنده از شرکت مدیریت فناوری بورس تهران یا فرابورس، و API توسعه‌دهنده رسمی رهاورد۳۶۵. برای داده رسمی باید مستقیم با TSETMC/فرابورس یا یک کارگزاری مجاز تماس بگیرید.

## ۷. کارگزاری‌ها و ثبت سفارش خودکار

- **API رسمی عمومی پیدا نشد** برای ایزی‌تریدر (مفید)، آساتریدر (آگاه)، رایان هم‌افزا، اکسیر و بقیه.
- **آگاه: شواهد متناقض.** یک وبلاگ فنی می‌گوید مستندات API آگاه بهتر است، ولی در باشگاه مشتریان آگاه (۲۰۲۲) نوشته شده امکان وب‌سرویس از طریق آگاه وجود ندارد. باید از خود کارگزاری بپرسید.
- مفید «سفارش هوشمند» دارد (قاعده‌محور داخل پنل) و اکسیر (بانک آینده) افزونه معاملات الگوریتمی معرفی کرده. این‌ها قابلیت درون پنل هستند، نه API برنامه‌نویسی.
- ربات‌های سرخطی روی GitHub (همه کم‌ستاره و بدون تأیید من): [mofid-autotrader](https://github.com/sajadghandehari/mofid-autotrader)، [shotgun-buyer](https://github.com/vhidvz/shotgun-buyer) (۱۷ ستاره، ۲۰۲۳)، [RaadBot](https://github.com/behnamtr364/RaadBot)، Nahayat-negar (نهایت‌نگر)، [MofidBot-cmd](https://github.com/ialphaw/MofidBot-cmd-). این‌ها معمولاً پنل کارگزاری را اتوماسیون می‌کنند. قبل از استفاده شرایط کارگزاری و ریسک مسدود شدن حساب را بررسی کنید و کد را کامل بخوانید، چون رمز و OTP شما را می‌گیرند.
- [tubeyou1592002/Trading_bot](https://github.com/tubeyou1592002/Trading_bot): ربات معاملاتی با پوشه brokers و اسکریپت‌های آگاه. ۰ ستاره و بسیار جدید. بررسی نکردم که سفارش واقعی می‌فرستد یا نه.

## ۸. ربات‌ها و داشبوردها

- [IranStock-Demo-Bot](https://github.com/Tttir01/IranStock-Demo-Bot): معامله مجازی روی داده TSETMC.
- [TSETMC-bot](https://github.com/irania9O/TSETMC-bot): ربات تلگرام (Pyrogram) برای دریافت اطلاعات.
- [OptionBourse](https://github.com/armantakestani/OptionBourse): ربات تلگرام اسکن اختیار و استراتژی.
- [strix-stock](https://github.com/straxico/strix-stock) (۳۲ ستاره): داشبورد شخصی.
- [iran-bourse-nav-extension](https://github.com/Mammad3861/iran-bourse-nav-extension): محاسبه NAV صندوق‌ها.
- [iran-market-board](https://github.com/moradisadegh1991-lab/iran-market-board): داشبورد بازار (در نتایج وب دیدم، بررسی نکردم).

## ۹. اختیار معامله

[tse-option](https://github.com/sm-sokout/tse-option)، [OptionBourse](https://github.com/armantakestani/OptionBourse)، [put-call-parity-arbitrage](https://github.com/OveysSayad/put-call-parity-arbitrage)، [iran-options-lab](https://github.com/mhemamiraouf-prog/iran-options-lab)، [navidrz/derivatives](https://github.com/navidrz/derivatives)، و ماژول اختیار در algotik-tse و BrsApi.

## ۱۰. هوش مصنوعی و ML

- [finsight-pro](https://github.com/Ali-Marandi/finsight-pro) (۱۱۰ ستاره، ۲۰۲۶-۰۸): اپ دسکتاپ تحلیل مالی با ۷ موتور، نسبت‌های مالی و پیش‌بینی ورشکستگی، داده TSETMC.
- [stock-assistant](https://github.com/Amin-TG/stock-assistant): دستیار GPT + TSETMC (۴ ستاره).
- [iran-stock-signal-detector](https://github.com/mohammadmehdimasoumi/iran-stock-signal-detector): XGBoost و Random Forest برای سیگنال خرید.
- [AI-Algo_TSE](https://github.com/HosseinSartip/AI-Algo_TSE): پلتفرم معاملات الگوریتمی هوشمند (جدید، ۰ ستاره).
- [sahamyab-sentiment-pipeline](https://github.com/e-Hajinezhad/sahamyab-sentiment-pipeline): خط لوله احساس‌سنجی توییت‌های سهامیاب.
- مدل‌های ParsBERT برای احساس‌سنجی فارسی روی Hugging Face (مثلاً `nimaafshar/parsbert-fa-sentiment-twitter`). عمومی‌اند، نه مخصوص مالی.
- مقاله: Jahangiri و Corazza (۲۰۲۶) با ParsBERT و SVM برای پیش‌بینی روند بورس تهران؛ Ghahfarrokhi و Shamsfard (۲۰۱۹) واژگان احساس حوزه سهام از سهامیاب.
- دیتاست مالی فارسی روی Hugging Face پیدا نشد. [sfmqrb/dataset](https://github.com/sfmqrb/dataset) و [semnan-university-ai/tsetmc-dataset](https://github.com/semnan-university-ai/tsetmc-dataset) قدیمی‌اند.

## ۱۱. شکاف‌ها

- هیچ UDF/datafeed ی برای TradingView با داده بورس ایران پیدا نشد.
- فریم‌ورک بک‌تست مخصوص بازار ایران (محدودیت نوسان روزانه، صف، تعدیل قیمت) پیدا نشد. [Xaleed/AdjustedPrice_P](https://github.com/Xaleed/AdjustedPrice_P) فقط تعدیل قیمت دارد.
- MCP برای سفارش‌گذاری وجود ندارد. bource-mcp عمداً این را ندارد.
- MCP برای TGJU یا رهاورد۳۶۵ پیدا نشد.

## ۱۲. ترکیب پیشنهادی برای کار با Claude Code

1. **داده و ابزار برای ایجنت:** `bource-mcp` یا `tsetmc-mcp` (فقط‌خواندنی).
2. **دانش API برای کدنویسی:** skill ی `algotik-tse-skill` و مرجع `tse-market-data`.
3. **کتابخانه در کد:** `algotik-tse` (جامع) یا `oxtapus` (Polars) یا `tsetmc-client` (JS).
4. **کدال:** `Codal-MCP` با کلید BrsApi، یا `codalpy`.
5. **بک‌تست و ML:** داده را با کتابخانه‌های بالا بگیرید و بک‌تست را خودتان بنویسید.

قبل از اتکا: هر کدام را ۱۰ دقیقه روی ماشین داخل ایران تست کنید، چون endpointها بی‌اطلاع عوض می‌شوند و بخش بزرگی از این پروژه‌ها جدید و کم‌ستاره‌اند.
