"""List Gemini models available to this API key that support the Live API."""
import os

from google import genai

client = genai.Client(api_key=os.environ["GEMINI_API_KEY"].strip().strip('"'))
for m in client.models.list():
    actions = m.supported_actions or []
    if "bidiGenerateContent" in actions:
        print("LIVE ", m.name)
