# NixOS:  nix-shell  then  python main.py
{ pkgs ? import <nixpkgs> {} }:
pkgs.mkShell {
  packages = [
    (pkgs.python3.withPackages (ps: with ps; [
      pyside6 numpy pandas requests beautifulsoup4 curl-cffi
    ]))
    pkgs.qt6.qtwayland
    pkgs.qt6.qtwebengine
  ];
}
