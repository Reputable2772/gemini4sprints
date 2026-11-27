{
  description = "Gemini4Sprints development environment with Google Cloud CLI";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
  };

  outputs =
    { self, nixpkgs }:
    let
      systems = [
        "x86_64-linux"
        "aarch64-linux"
        "x86_64-darwin"
        "aarch64-darwin"
      ];
      forAllSystems = f: nixpkgs.lib.genAttrs systems (system: f nixpkgs.legacyPackages.${system});
    in
    {
      devShells = forAllSystems (
        pkgs:
        let
          linuxLibPath = pkgs.lib.makeLibraryPath [
            pkgs.stdenv.cc.cc.lib
            pkgs.zlib
          ];
        in
        {
          default = pkgs.mkShell {
            packages = with pkgs; [
              google-cloud-sdk
              curl
              jq
              python312
              uv
              nodejs_22
              duckdb
              sqlite
              yt-dlp
            ];

            env = {
              UV_PYTHON_PREFERENCE = "only-system";
              UV_PYTHON = "${pkgs.python312}/bin/python3";
            };

            shellHook = ''
              unset PYTHONPATH
              export UV_PYTHON_PREFERENCE="only-system"
              export UV_PYTHON="${pkgs.python312}/bin/python3"
            ''
            + pkgs.lib.optionalString pkgs.stdenv.hostPlatform.isLinux ''
              export LD_LIBRARY_PATH="${linuxLibPath}''${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
            ''
            + ''
              if [[ $- == *i* ]]; then
                echo "Gemini4Sprints devShell ready ($(gcloud --version | head -n 1))"
              fi
            '';
          };
        }
      );
    };
}
