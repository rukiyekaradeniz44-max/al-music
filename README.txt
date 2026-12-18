AL MUSIC v3 - HeartMuLa + MP3 + MP4 Kurulum Kılavuzu
====================================================

Özellikler:
- Ana motor: Senin mevcut HeartMuLa bağlantın (mrfakename/HeartMuLa - gradio_client)
- Otomatik 192 kbps MP3 dönüşümü ve indirme (dahili ffmpeg ile)
- Yedek enstrümantal motor: HeartMuLa geçici olarak meşgul/kapalı olursa
  seçtiğin sürede (30/60/90/120 sn) enstrümantal MP3 üretir
- Gerçek MP4 klip oluşturucu: Fotoğrafları ve şarkını birleştirip MP4 olarak indirir

Kurulum:
1) Eski siyah sunucu penceresini kapat.
2) ZIP dosyasını bilgisayarında bir klasöre çıkar.
3) Windows: baslat_windows.bat dosyasına çift tıkla.
   macOS / Linux: Terminalde ./baslat_mac_linux.sh çalıştır.
4) Tarayıcıda http://localhost:8000 adresini aç.

İsteğe bağlı ayarlar (ayarlar.env):
- HF_TOKEN= : Hugging Face tokenin varsa ekleyebilirsin (daha yüksek kota için).
- FALLBACK_TO_SYNTH=0 : HeartMuLa yanıt vermezse yedek enstrümantal üretmeyi kapatır.
