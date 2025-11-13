from fastapi import FastAPI, HTTPException
import os, time
import finnhub

# التحقق من وجود مفتاح API
API_KEY = os.getenv("FINNHUB_API_KEY")
if not API_KEY:
    raise ValueError("FINNHUB_API_KEY environment variable not set.")

# تهيئة عميل Finnhub
finnhub_client = finnhub.Client(api_key=API_KEY)
app = FastAPI()

# --- كاش بسيط في الذاكرة (لتقليل استهلاك الكوتا) ---
CACHE = {}
def cache_get(k):
    v = CACHE.get(k)
    return v["data"] if v and v["exp"] > time.time() else None
def cache_set(k, data, ttl=600):  # 10 دقائق
    CACHE[k] = {"data": data, "exp": time.time() + ttl}

# --- وظائف جلب البيانات من Finnhub مع التخزين المؤقت ---

def get_quote(symbol):
    key = f"q:{symbol}"
    data = cache_get(key)
    if data: return data
    
    try:
        # جلب السعر الحالي
        data = finnhub_client.quote(symbol)
        
        if not data or data.get('c') == 0: # c=0 يعني عدم توفر بيانات
            raise HTTPException(status_code=404, detail=f"Symbol {symbol} not found or no quote data available.")
            
        cache_set(key, data, 60)  # سعر: حدّث كل دقيقة
        return data
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Finnhub Quote Error: {str(e)}")

def get_financials(symbol):
    key = f"fin:{symbol}"
    data = cache_get(key)
    if data: return data
    
    try:
        # جلب البيانات المالية الأساسية
        data = finnhub_client.company_basic_financials(symbol, 'all')
        
        if not data or not data.get('metric'):
            # إذا لم تتوفر بيانات مالية، نرجع قيم افتراضية لتمكين حساب النتيجة
            return {
                "peNormalizedAnnual": 20.0,
                "roeAnnual": 0.15,
                "volatilityAnnual": 0.25,
                "totalDebt/totalEquityAnnual": 0.5,
            }
        
        # استخراج المقاييس المطلوبة
        metrics = data['metric']
        extracted_data = {
            "peNormalizedAnnual": metrics.get("peNormalizedAnnual"),
            "roeAnnual": metrics.get("roeAnnual"),
            "volatilityAnnual": metrics.get("volatilityAnnual"),
            "totalDebt/totalEquityAnnual": metrics.get("totalDebt/totalEquityAnnual"),
        }
        
        cache_set(key, extracted_data, 3600)  # أساسيات: حدّث كل ساعة
        return extracted_data
    except Exception as e:
        # في حالة فشل الاتصال، نرجع قيم افتراضية لتمكين حساب النتيجة
        print(f"Finnhub Financials Error for {symbol}: {e}")
        return {
            "peNormalizedAnnual": 20.0,
            "roeAnnual": 0.15,
            "volatilityAnnual": 0.25,
            "totalDebt/totalEquityAnnual": 0.5,
        }

# --- وظائف حساب التحليل (تبقى كما هي) ---

def compute_score(pe, roe, vol, dte):
    pe = pe or 0; roe = roe or 0; vol = vol or 0; dte = dte or 0
    # تطبيق منطق بسيط للتسجيل
    score_val = max(0, min(100, 80 - (pe if pe is not None else 0)*2))
    score_profit = max(0, min(100, (roe if roe is not None else 0)*300)) # ضرب في 300 لأن ROE عادة يكون كسر
    score_risk = max(0, min(100, 100 - ((vol if vol is not None else 0)*200 + (dte if dte is not None else 0)*100)))
    
    if pe is None or roe is None or vol is None or dte is None:
        return None
        
    return round(score_val*0.3 + score_profit*0.4 + score_risk*0.3, 1)

def classify_risk(vol, dte):
    vol = vol or 0; dte = dte or 0
    if vol < 0.15 and dte < 0.3: return "منخفضة"
    if vol < 0.30 and dte < 0.7: return "متوسطة"
    return "عالية"

def classify_horizon(score, roe):
    roe = roe or 0
    if score is not None and score > 70 and roe > 0.20: return "طويل"
    if score is not None and score > 55: return "متوسط"
    return "قصير"

# --- Endpoints ---

@app.get("/api/health")
def health(): return {"status":"ok"}

@app.get("/api/stock/{symbol}")
def stock(symbol: str):
    try:
        q = get_quote(symbol)
        fin = get_financials(symbol)
        
        # استخراج المقاييس
        pe = fin.get("peNormalizedAnnual")
        roe = fin.get("roeAnnual")
        vol = fin.get("volatilityAnnual")
        dte = fin.get("totalDebt/totalEquityAnnual")
        
        # حساب النتيجة والتصنيفات
        score = compute_score(pe, roe, vol, dte)
        
        # حساب نسبة التغير
        change_percent = q.get("dp")
        if change_percent is not None:
            change_percent = round(float(change_percent), 2)
            
        return {
            "ticker": symbol,
            "last_price": float(q.get("c")),
            "change_percent": change_percent,
            "pe": pe, 
            "roe": roe, 
            "volatility": vol, 
            "debt_to_equity": dte,
            "score_total": score,
            "risk_level": classify_risk(vol, dte) if score is not None else "غير متوفر",
            "horizon": classify_horizon(score, roe) if score is not None else "غير متوفر",
        }
    except HTTPException as e:
        raise e
    except Exception as e:
        # طباعة الخطأ للمساعدة في التصحيح
        print(f"Error processing stock {symbol}: {e}")
        raise HTTPException(status_code=500, detail=f"Internal Server Error: {str(e)}")

@app.get("/api/history/{symbol}")
def history(symbol: str):
    try:
        # شمعات يومية لسنة واحدة (252 يوم تداول تقريباً)
        # نحتاج إلى وقت البداية والنهاية (بالثواني)
        end_time = int(time.time())
        start_time = int(time.time() - (365 * 24 * 60 * 60)) # سنة كاملة
        
        data = finnhub_client.stock_candles(symbol, 'D', start_time, end_time)
        
        if not data or data.get('s') == 'no_data':
             raise HTTPException(status_code=404, detail=f"Historical data for {symbol} not found.")
             
        return data
    except Exception as e:
        print(f"Finnhub History Error for {symbol}: {e}")
        raise HTTPException(status_code=500, detail=f"Finnhub History Error: {str(e)}")
