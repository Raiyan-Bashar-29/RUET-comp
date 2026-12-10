"""Production entry point: one uvicorn worker on $PORT (state is in memory, so never more)."""
import os

import uvicorn

if __name__ == "__main__":
    uvicorn.run("app.main:app", host="0.0.0.0", port=int(os.environ.get("PORT", "8000")),
                workers=1, log_level="warning")
