# EPUB para HTML Limpo & Audiolivro MP3

Ferramenta simples em Python + `.bat` para transformar arquivos `.epub` em **HTML limpo** (pronto para leitura em voz alta no Microsoft Edge) e em **audiolivros `.mp3`** usando as vozes neurais do Microsoft Edge (`edge-tts`).

## Como usar

1. Coloque seus arquivos `.epub` dentro da pasta `livros/`.
2. Execute **`1-epub-para-html.bat`**:
   - Escolha o livro (ou aperte `T` para converter todos de uma vez).
   - Gera o HTML limpo em `output/<Nome do Livro>/<Nome do Livro>.html`, removendo páginas de créditos/direitos/propagandas, convertendo letras capitulares em imagem para texto e adicionando um botão discreto para voltar onde você parou de ler.
3. Execute **`2-html-para-mp3.bat`**:
   - Detecta todos os livros `.html` dentro de `output/`.
   - Escolha o livro, a voz neural do Edge (Thalita, Francisca, Antonio, etc.) e a velocidade.
   - Gera o audiolivro completo em `output/<Nome do Livro>/<Nome do Livro>.mp3` com concorrência adaptativa, barra de progresso em tempo real e cache por trecho (retoma de onde parou caso seja interrompido).

## Requisitos

- Windows com **Python 3.10+** instalado no `PATH`.
- As dependências (`beautifulsoup4`, `lxml` e `edge-tts`) são instaladas automaticamente pelos arquivos `.bat` na primeira execução.
- Opcional: `pillow` e `numpy` para reconhecimento visual de capitulares sem atributo `alt`.
