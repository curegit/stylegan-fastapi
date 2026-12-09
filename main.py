#!/usr/bin/env python3

if __name__ == "__main__":
    import uvicorn

    uvicorn.run("main:app", reload=False)
else:
    from api import StyleGANFastAPI as API

    app = API(debug=False)
