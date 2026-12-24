# HTTPS local para usar a câmera do celular

O celular e o computador precisam estar na mesma rede. O servidor bloqueia a escuta em um endereço de rede sem certificado TLS. Não compartilhe a chave privada da CA local.

1. No computador, descubra o IP local da interface Wi-Fi/Ethernet e reserve esse IP no roteador para que ele não mude.

   ```bash
   hostname -I
   ```

2. Instale `mkcert` seguindo o [README oficial](https://github.com/FiloSottile/mkcert#installation), então crie uma CA local confiável no computador:

   ```bash
   mkcert -install
   ```

3. Gere o certificado para o IP que o celular vai abrir e para o nome local, substituindo os exemplos:

   ```bash
   mkcert -cert-file gabarito-cert.pem -key-file gabarito-key.pem 192.168.1.50
   ```

   O IP usado na barra do navegador precisa estar incluído no certificado. Os arquivos `.pem` e `.key` são ignorados pelo Git neste projeto.

4. Instale no celular somente o certificado público `rootCA.pem` da CA local (`mkcert -CAROOT` mostra a pasta). No iOS, instale o perfil e ative confiança completa nas configurações de certificados. No Android, instale a CA do usuário; a confiança de certificados locais varia por versão e navegador. O navegador precisa aceitar o certificado sem aviso para liberar a câmera. As instruções móveis estão no [guia oficial do mkcert](https://github.com/FiloSottile/mkcert#mobile-devices).

5. Inicie o serviço no computador com TLS. Use a mesma chave da API configurada no restante do README:

   ```bash
   export OMR_API_KEY='troque-por-uma-chave-local'
   export OMR_HOST=0.0.0.0
   export OMR_PORT=8000
   export OMR_TLS_CERTFILE="$PWD/gabarito-cert.pem"
   export OMR_TLS_KEYFILE="$PWD/gabarito-key.pem"
   omr-api
   ```

6. No computador, abra `https://192.168.1.50:8000/` usando o IP certificado. Na tela de leitura, selecione avaliação e turma, informe esse mesmo endereço HTTPS no campo de pareamento e gere o QR. Abra-o no celular, permita a câmera e mantenha os quatro marcadores no enquadramento.

7. Restrinja a porta 8000 à rede local no firewall. Este servidor destina-se a desenvolvimento e teste; não o publique na internet.

O mkcert cria uma autoridade certificadora local e instala sua confiança no computador; o servidor ainda precisa receber explicitamente o certificado e a chave. Para o celular, é necessário instalar a CA pública, e a configuração é específica do sistema e navegador. Nunca transfira `rootCA-key.pem`; quem obtiver esse arquivo pode emitir certificados aceitos pela CA local.
