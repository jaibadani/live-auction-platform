from fastapi import FastAPI

from app.api import accounts, auctions, catalog, errors


def create_app() -> FastAPI:
    app = FastAPI(title="Live Auction Platform")
    errors.install(app)
    for module in (accounts, catalog, auctions):
        app.include_router(module.router)

    @app.get("/healthz", tags=["ops"])
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    return app


app = create_app()
