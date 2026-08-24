<p align="right"><a href="README.md">Read in English (US)</a></p>

# TomatoHud (beta)

Um HUD de FPS/hardware pra Linux que gruda em **qualquer jogo já rodando**,
sem precisar fechar e reabrir nada, sem `LD_PRELOAD` e sem depender do
jogo cooperar. Mostra FPS real, frametime, uso/clock/temperatura/consumo
de CPU e GPU, RAM e VRAM.

## Como funciona

A maioria dos overlays de FPS no Linux depende de `LD_PRELOAD` interceptando
`glXSwapBuffers`/`vkQueuePresentKHR` — o que só funciona se você abrir o
jogo *através* da ferramenta, e quebra completamente com apps em sandbox
(Flatpak) ou engines que pulam a função pública e chamam o driver direto
(comum em engines modernas, incluindo Mesa).

O TomatoHud usa **uprobes** (kernel, via `bpftrace`) em vez disso: planta um
gatilho diretamente no ponto de apresentação de frame que o processo já tem
carregado — testa vários candidatos em ordem de prioridade (X11 Present,
driver Mesa, GLX, EGL, Wayland) e **verifica de verdade que o candidato é
chamado** antes de aceitar, não só que o símbolo existe. Se o hook secar no
meio do jogo (o app trocou de caminho de renderização), ele revalida
sozinho. Isso funciona em processos já rodando, atravessa sandboxes
(Flatpak) automaticamente, e não precisa que o jogo coopere.

## Testado em

- **Distro:** Linux Mint 22.3 (Zena)
- **Kernel:** 6.8.0-117-lowlatency
- **Sessão gráfica:** X11, Cinnamon (`X-Cinnamon`)
- **CPU:** Intel Xeon E5-2683 v4
- **GPU:** NVIDIA GeForce RTX 3050 6GB (driver proprietário 595.84, `nvidia-smi`)

Os atalhos globais e o modo mover dependem de X11 (usam `python-xlib`
direto) — não devem funcionar em Wayland puro sem XWayland.

## Requisitos

- Linux com `bpftrace` (kernel com suporte a uprobes -- praticamente
  qualquer kernel moderno tem)
- `sudo` (o `bpftrace` precisa de privilégio pra plantar o uprobe)
- `python3-xlib`, `xdotool`, `wmctrl`
- Tkinter (`python3-tk`)

## Uso

```bash
tomatohud                    # abre o HUD
tomatohud --stop              # fecha
tomatohud --list              # lista janelas abertas pra escolher e grudar
tomatohud --pid <N>           # gruda direto no PID N
tomatohud --attach [segundos] # espera um app novo abrir (padrão 3s) e gruda nele sozinho
tomatohud --run <comando...>  # abre um comando já com o hook
tomatohud --help
```

`--attach` detecta o app novo de duas formas em paralelo (janela X11 nova
com PID exposto, e processo novo com biblioteca gráfica carregada), então
funciona até com apps minimalistas que não expõem PID via X11.

## Atalhos (dentro do HUD)

- **F12** -- mostra/esconde
- **Shift+F12** -- reseta a média de FPS
- **Ctrl+F12** -- fecha o TomatoHud
- **F12 + M** -- liga/desliga o modo mover: com o modo ligado, segura o
  botão esquerdo do mouse em qualquer lugar da tela e arrasta pra mover o
  HUD; scroll aumenta/diminui o tamanho. Aperta de novo pra desligar e
  salvar.
- **F12 + E** -- igual ao modo mover, mas pra usar dentro de um jogo em
  tela cheia: manda um Super+D pra revelar o HUD, entra no modo edição;
  aperta F12+E de novo pra salvar e restaurar as janelas.
- **F12 + O** -- abre/fecha o painel de opções (cor de fundo,
  transparência, quais linhas mostrar).

As combinações com F12 não precisam ser simultâneas: aperta o F12
primeiro, depois a letra em até ~1,5s, sem pressa. A letra sempre tem
que vir *depois* do F12, nunca antes -- M/E/O são teclas normais no
resto do tempo (digitar elas em qualquer outro lugar não é afetado), só
ficam "de olho" nesse ~1,5s logo depois de um F12 de verdade.

O HUD some sozinho quando o jogo hookado fecha ou é minimizado, e volta
quando ele é restaurado (sem brigar com o F12 manual).

## Limitações conhecidas (beta)

- Precisa de `sudo` pra cada attach (o `bpftrace` exige privilégio pra
  plantar o uprobe) -- não tem como contornar isso mantendo a técnica.
- Detecção de hardware é focada em AMD/Intel (via `hwmon`/`amdgpu`) e
  NVIDIA (via `nvidia-smi`); outras combinações podem não mostrar tudo.
- Em placas NVIDIA, as estatísticas de GPU precisam do driver
  **proprietário** instalado (`nvidia-smi` tem que funcionar). O driver
  aberto `nouveau` não expõe sensor nenhum de hwmon/VRAM pras GPUs NVIDIA
  recentes, então o nome da placa aparece mas toda linha de estatística
  fica em branco -- e a performance em si também cai bastante, já que o
  nouveau não consegue destravar o clock direito em GPUs Turing/Ampere.
- Testado em Cinnamon/X11. Em Wayland puro (sem XWayland) os atalhos
  globais e o modo mover não devem funcionar, já que dependem de X11.

## Licença

MIT

---

## Modo de instalação e execução passo a passo

1. **Instala as dependências:**
   ```bash
   sudo apt install bpftrace xdotool wmctrl python3-tk python3-xlib
   ```
2. **Clona o repositório** dentro de `~/.local/share`:
   ```bash
   git clone https://github.com/ddkznx/tomatohud.git ~/.local/share/tomatohud
   ```
3. **Deixa os scripts executáveis:**
   ```bash
   chmod +x ~/.local/share/tomatohud/tomatohud-cli ~/.local/share/tomatohud/hook/tomatohud-*
   ```
4. **Cria o comando `tomatohud`** no seu `PATH`:
   ```bash
   mkdir -p ~/.local/bin
   ln -s ~/.local/share/tomatohud/tomatohud-cli ~/.local/bin/tomatohud
   ```
   Garante que `~/.local/bin` está no seu `PATH` (adiciona
   `export PATH="$HOME/.local/bin:$PATH"` no seu `~/.bashrc` ou
   `~/.zshrc` se não estiver, e reabre o terminal).
5. **Abre seu jogo normalmente** (do jeito que você sempre abre — Steam,
   Flatpak, binário nativo, não importa).
6. **Gruda o HUD nele.** Escolhe o jeito mais fácil pra você:
   ```bash
   tomatohud --list          # escolhe a janela do jogo numa lista
   # ou
   tomatohud --pid $(pgrep -f nome-do-jogo)
   # ou, ANTES de abrir o jogo:
   tomatohud --attach        # depois abre o jogo em até 3 segundos
   ```
   Vai pedir sua senha de `sudo` -- é o `bpftrace` plantando o uprobe,
   é esperado.
7. **Confere o HUD** -- já deve estar mostrando o FPS ao vivo. Se
   estiver em `--`, espera uns segundos; algumas engines demoram um
   pouco pro primeiro frame ser confirmado.
8. **Reposiciona** se quiser: segura `F12`, aperta `M`, arrasta pra onde
   quiser com o botão esquerdo do mouse segurado, dá scroll pra
   redimensionar, e aperta `F12+M` de novo pra salvar.
9. **Quando terminar**, fecha com `tomatohud --stop` (ou `Ctrl+F12`
   dentro do HUD).
