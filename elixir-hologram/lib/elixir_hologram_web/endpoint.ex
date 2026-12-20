# elixir-hologram/lib/elixir_hologram_web/endpoint.ex
defmodule ElixirHologramWeb.Endpoint do
  use Phoenix.Endpoint, otp_app: :elixir_hologram

  @session_options [
    store: :cookie,
    key: "_elixir_hologram_key",
    signing_salt: Application.compile_env!(:elixir_hologram, :session_signing_salt)
  ]

  plug Plug.Static,
    at: "/",
    from: :elixir_hologram,
    only: ["hologram" | ElixirHologramWeb.static_paths()]

  plug Plug.RequestId

  plug Plug.Parsers,
    parsers: [:urlencoded, :json],
    pass: ["*/*"],
    json_decoder: Phoenix.json_library()

  plug Plug.Head
  plug Plug.Session, @session_options
  plug Hologram.Router
  plug ElixirHologramWeb.Router
end
