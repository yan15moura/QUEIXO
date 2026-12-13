# QUEIXO

Juiz local de C++ para treinar para a Maratona de Programação. O QUEIXO compila sua solução, executa os testes da questão e indica a primeira diferença entre a saída obtida e a esperada.

## Baixar para Windows

Baixe `QUEIXO.exe` na página de [Releases](https://github.com/yan15moura/QUEIXO/releases) e abra o arquivo. A versão portátil para Windows de 64 bits inclui o Python, o compilador C++ e o depurador.

## Usar

1. Escolha uma questão pelo ano, assunto, dificuldade ou pela busca. O catálogo tem 255 questões da primeira fase da Maratona, de 2005 a 2026.
2. Clique em **Fazer questão** para abrir o enunciado e baixar os testes. Os arquivos são baixados do Google Drive conforme o uso. As últimas dez questões ficam no cache local.
3. Arraste seu `.cpp` para o painel de código ou escolha o arquivo pelo botão. Clique em **Rodar testes**.
4. Clique em um resultado para ver a entrada, sua saída e a saída esperada. **Last Test** repete a última rodada. **Last Input** repete o último arquivo de entrada com o depurador.

O limite de tempo padrão é de 1000 ms por arquivo de entrada e pode ser ajustado ou desativado. A execução continua após exceder o limite, para que o resultado da comparação possa ser exibido.

## Executar a partir do código-fonte

No Windows, com Python 3.10 ou posterior com Tkinter e um compilador `g++` disponível no `PATH`, execute:

```powershell
python .\QUEIXO.pyw
```

Também é possível colocar um compilador em `MinGW64/bin/g++.exe` ao lado do código. Para usar o depurador, disponibilize `gdb.exe` em `debugger/`.

## Gerar o executável

Com o compilador e o depurador nos caminhos acima, instale o PyInstaller e execute:

```powershell
python -m pip install pyinstaller
python -m PyInstaller QUEIXO.spec
```

O executável será gerado em `dist/QUEIXO.exe`. Veja a [origem e os avisos dos componentes incluídos](TERCEIROS.md).


## Capturas do QUEIXO

**Rodada aprovada**

<img width="1202" height="932" alt="QUEIXO com catálogo de questões, rodada aprovada e tempos por teste" src="https://github.com/user-attachments/assets/5efe7156-2d9b-42cd-82db-3e400ad9f0bd" />


**Saída incorreta**

<img width="1202" height="932" alt="QUEIXO sinalizando saída incorreta na linha 1" src="https://github.com/user-attachments/assets/6ee837f8-58f5-4bd0-a55c-b529dfda1aa8" />


**Comparação linha por linha**

<img width="1142" height="612" alt="Comparação numerada da entrada, da saída do programa e da saída esperada, com divergências em vermelho" src="https://github.com/user-attachments/assets/b5da2d96-f135-4c48-bb1c-6d0509d3f8ff" />

