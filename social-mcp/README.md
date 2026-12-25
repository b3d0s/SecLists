# social-mcp

שרת MCP לניהול חשבונות ברשתות חברתיות מתוך Claude, או מכל לקוח MCP אחר: פרסום, תזמון, עריכה, מחיקה, תגובות, הגדרות פרופיל ואנליטיקות.

השרת רץ על המחשב שלך ומתחבר ישירות ל-API הרשמי של כל רשת, בלי שירות מתווך ובלי דמי מנוי. הוא לא מגביל את מספר החשבונות, הפרסומים או התזמונים. המגבלות היחידות הן אלה שהרשתות עצמן קובעות.

## מה אפשר לעשות בכל רשת

| | פרסום | תזמון | עריכת פוסט | מחיקה | תגובות | הגדרות פרופיל | אנליטיקות |
|---|---|---|---|---|---|---|---|
| YouTube | ✅ | ✅ ברשת | ✅ | ✅ | ✅ | ✅ תיאור, מילות מפתח, באנר, מדינה | ✅ מלאות |
| Facebook (עמוד) | ✅ | ✅ ברשת, עד 29 יום | ✅ טקסט | ✅ | ✅ | ✅ פרטים ותמונה | ✅ |
| Instagram | ✅ | תור מקומי | רק הפעלת תגובות | ✅ | ✅ | ❌ | ✅ |
| Threads | ✅ | תור מקומי | ❌ | ✅ | ✅ | ❌ | ✅ |
| TikTok | ✅ | תור מקומי | ❌ | ❌ | ❌ | ❌ | מונים בלבד |
| X | ✅ | תור מקומי | ❌ | ✅ | ✅ 7 ימים אחרונים | ❌ | ✅ לפי פוסטים |
| LinkedIn | ✅ | תור מקומי | ✅ טקסט | ✅ | ✅ באישור | ❌ | ✅ באישור |
| Bluesky | ✅ | תור מקומי | ❌ | ✅ | ✅ | ✅ | לייקים, שיתופים ותגובות |

❌ = הרשת לא מאפשרת את זה ב-API הרשמי. הודעות פרטיות (DM) ומודעות ממומנות לא כלולות בגרסה הזו.

## התקנה

צריך Python 3.10 ומעלה. מתוך התיקייה הזו:

```bash
pipx install .        # או: uv tool install .
mkdir -p ~/.social-mcp
cp .env.example ~/.social-mcp/.env
```

## חיבור הרשתות

לכל רשת (חוץ מ-Bluesky) יוצרים פעם אחת אפליקציית מפתחים, רושמים בה את כתובת החזרה `http://localhost:8787/callback`, וממלאים את המזהים ב-`~/.social-mcp/.env`. אחר כך מחברים:

```bash
social-mcp connect youtube
social-mcp connect meta        # עמודי Facebook + חשבונות Instagram שמקושרים אליהם
social-mcp connect tiktok      # וגם: threads, x, linkedin, bluesky
social-mcp accounts            # מה מחובר
```

אפשר לחבר כמה חשבונות באותה רשת: מריצים שוב את `connect`.

| רשת | איפה | חשוב לדעת |
|---|---|---|
| YouTube | [Google Cloud](https://console.cloud.google.com): להפעיל YouTube Data API v3 ו-YouTube Analytics API, וליצור OAuth client מסוג Desktop | סרטונים מפרויקט שלא עבר audit של YouTube **ננעלים כפרטיים**. כשהאפליקציה במצב Testing ההתחברות פגה אחרי 7 ימים |
| Instagram + Facebook | [Meta for Developers](https://developers.facebook.com) | חשבון Instagram חייב להיות מקצועי ומקושר לעמוד Facebook. לחשבונות שלך מספיק מצב פיתוח, כל עוד יש לך תפקיד באפליקציה |
| Threads | אותה אפליקציית Meta, תחת Threads | כתובת החזרה חייבת להיות https: `https://localhost:8787/callback`. הדף לא ייטען, ומדביקים את הכתובת בטרמינל |
| TikTok | [TikTok for Developers](https://developers.tiktok.com): Login Kit (Desktop) ו-Content Posting API עם Direct Post | עד שהאפליקציה עוברת audit אפשר לפרסם **רק כפרטי** (`SELF_ONLY`) |
| X | [X Developer Console](https://console.x.com): OAuth 2.0 עם Read and write | ה-API בתשלום לפי שימוש |
| LinkedIn | [LinkedIn Developers](https://developer.linkedin.com): Sign In with OpenID Connect ו-Share on LinkedIn | עמודי חברה, תגובות ואנליטיקות דורשים אישור ל-Community Management API והרחבת `LINKEDIN_SCOPES`. מתחברים מחדש כל 60 יום |
| Bluesky | בהגדרות החשבון: App passwords | לא צריך אפליקציה |

## חיבור ל-Claude

**Claude Code:**

```bash
claude mcp add social --scope user -- social-mcp
```

**Claude Desktop**, בקובץ `claude_desktop_config.json`:

```json
{ "mcpServers": { "social": { "command": "social-mcp" } } }
```

השרת מקומי, ולכן הוא זמין ל-Claude שרץ על אותו מחשב, ולא לאפליקציה בנייד או ל-claude.ai בדפדפן.

## דוגמאות

- "תעלה את `~/Videos/news.mp4` ליוטיוב, אינסטגרם וטיקטוק, ותסמן שנוצר ב-AI"
- "תתזמן את הפוסט הזה למחר ב-18:00 בכל החשבונות"
- "תביא אנליטיקות של 28 הימים האחרונים מכל הרשתות ותגיד מה עבד"
- "תראה תגובות חדשות על הסרטון האחרון ותציע תשובות"

## תזמון

YouTube ו-Facebook מחזיקים את הפוסט אצלם, והמחשב יכול להיות כבוי. בשאר הרשתות הפוסט מחכה בתור מקומי, ובזמן הפרסום צריך להיות פתוח Claude או לרוץ:

```bash
social-mcp scheduler
```

פוסט שאיחר ביותר מ-6 שעות מסומן `missed` ולא מתפרסם (אפשר לשנות עם `SOCIAL_MCP_LATE_HOURS`).

## אבטחה

- אסימוני הגישה שמורים **ללא הצפנה** ב-`~/.social-mcp/social.db`, בהרשאות קריאה למשתמש שלך בלבד. אל תשתף את התיקייה.
- מחיקה דורשת אישור מפורש (`confirm=true`).
- אפשר להעלות רק קובצי תמונה ווידאו.
- פרסום לא נשלח שוב אוטומטית. אם הקשר נקטע באמצע, הסטטוס הוא `unknown`, וצריך לבדוק בחשבון לפני ניסיון נוסף.

## פיתוח

```bash
pip install -e ".[dev]" && pytest
```

הבדיקות עובדות מול תשובות מדומות ולא פונות לרשתות. הגרסאות של Meta ו-LinkedIn ניתנות להחלפה ב-`META_API_VERSION` ו-`LINKEDIN_VERSION`.
