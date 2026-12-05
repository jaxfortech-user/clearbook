from fastapi import APIRouter, HTTPException, Depends
from pydantic import BaseModel, Field
from typing import List, Literal
from app.core.deps import get_current_user

router = APIRouter()


class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=12000)


class ChatRequest(BaseModel):
    messages: List[ChatMessage] = Field(min_length=1, max_length=30)


class ChatResponse(BaseModel):
    reply: str


SYSTEM_PROMPT = """You are an expert CA Assistant for a UAE Chartered Accountant practice management platform called Clearbook.

You specialise in:
- UAE VAT (Value Added Tax) — Federal Decree-Law No. 8 of 2017
- UAE Corporate Tax — Federal Decree-Law No. 47 of 2022
- Accounting and bookkeeping for UAE businesses
- TallyPrime accounting software
- Financial statement preparation
- Document processing and voucher management

Always provide accurate, practical guidance. When discussing tax matters, remind the CA to verify against current FTA guidelines. Be concise and professional."""


@router.post("", response_model=ChatResponse)
async def chat(request: ChatRequest, user=Depends(get_current_user)):
    try:
        from openai import AsyncOpenAI
        from app.core.config import settings

        api_key = settings.OPENAI_API_KEY
        if not api_key:
            raise HTTPException(status_code=500, detail="OPENAI_API_KEY not configured")

        client = AsyncOpenAI(api_key=api_key, timeout=45, max_retries=1)
        messages = [{"role": "system", "content": SYSTEM_PROMPT}]
        for msg in request.messages:
            messages.append({"role": msg.role, "content": msg.content})

        response = await client.chat.completions.create(
            model="gpt-4o-mini",
            messages=messages,
            max_tokens=1024,
            temperature=0.3,
        )
        return ChatResponse(reply=response.choices[0].message.content)

    except HTTPException:
        raise
    except ImportError:
        raise HTTPException(status_code=500, detail="Run: pip install openai")
    except Exception as e:
        raise HTTPException(status_code=500, detail="The assistant is temporarily unavailable. Retry shortly.")