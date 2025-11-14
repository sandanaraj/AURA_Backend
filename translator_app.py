# backend/translator_app.py
from fastapi import FastAPI, Query
from googletrans import Translator

app = FastAPI(title="AURA Translation Service")

translator = Translator()

@app.get("/to_english")
def to_english(q: str = Query(..., description="Text to translate to English")):
    """
    Detect source language and translate to English
    """
    try:
        result = translator.translate(q, dest="en")
        return {
            "translated_text": result.text,
            "src_lang": result.src,
            "dest_lang": "en"
        }
    except Exception as e:
        return {"error": str(e)}

@app.get("/from_english")
def from_english(
    q: str = Query(..., description="English text to translate back"),
    target: str = Query(..., description="Target language code")
):
    """
    Translate chatbot reply back to user's original language
    """
    try:
        result = translator.translate(q, dest=target)
        return {
            "translated_text": result.text,
            "src_lang": "en",
            "dest_lang": target
        }
    except Exception as e:
        return {"error": str(e)}

# Run on port 6000
if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=6000)
