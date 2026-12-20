def get_hello_message() -> str:
    """Returns a simple greeting message."""
    return "Hello, SwarmForge Studio!"


def main() -> None:
    """Main entry point of the application."""
    message = get_hello_message()
    print(message)


if __name__ == "__main__":
    main()
