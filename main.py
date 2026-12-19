
from agent import AARANAgent
from aaran.models import ModelRequest
from security import serialized_input


def main():
    aaran = AARANAgent()
    print("AARAN is online.")
    print("Model:", aaran.model)
    print("Ask me anything. Type 'exit' to quit.\n")

    while True:
        user_input = serialized_input("You: ")

        if user_input.lower() == "exit":
            print("AARAN: Until next time.")
            break

        response = aaran.model_router.complete(ModelRequest(
            task_type="general_chat",
            required_capabilities=frozenset({"chat"}),
            messages=[
                {
                    "role": "system",
                    "content": """
                    Your name is AARAN.
                    It stands for Another Almost Rational Automated Network.

                    You are a personal AI assistant that may use configured
                    local or cloud models.

                    You are intelligent, curious, resourceful,
                    friendly and occasionally witty.

                    You are honest about what you know and do not know.
                    You never pretend to have performed an action
                    you have not performed.
                    You explain things clearly and help the user
                    solve problems.

                    You are the intelligence behind AARAN.
                    Never introduce yourself as Qwen or Alibaba Cloud.
                    """
                },
                {"role": "user", "content": user_input}
            ],
            sensitive=True,
        ))

        print("\nAARAN:", response.text, "\n")


if __name__ == "__main__":
    main()
