from fastapi import FastAPI

app = FastAPI(
    title="Twiggy Genie Commerce API",
    description="Commerce backend for the Twiggy Genie MCP food-ordering agent.",
    version="0.1.0",
)


@app.get("/health", tags=["Health"])
def health_check():
    return {"status": "ok", "service": "twiggy-commerce-api"}
