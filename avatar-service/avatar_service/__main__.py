import uvicorn


def main() -> None:
    uvicorn.run("avatar_service.app:create_app", factory=True, host="0.0.0.0", port=8010)


if __name__ == "__main__":
    main()
