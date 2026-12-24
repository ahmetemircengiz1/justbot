// Every text the hosted page shows (API-052): Turkish and English, the same keys in both.

export const tr = {
  title: "Sohbet",
  loading: "Yükleniyor…",
  privacyNote: "Sorularınız kişisel veriler maskelenerek işlenir ve en çok 90 gün saklanır.",
  privacyLink: "Aydınlatma metni",
  chooseBot: "Hangi asistanla konuşmak istersiniz?",
  chooseBotFirst: "Önce yukarıdan bir asistan seçin.",
  routeHint: "Bir asistan seçin ya da sorunuzu doğrudan yazın; uygun asistanı biz bulalım.",
  chooseForQuestion: "Bu soruyu hangi asistan cevaplasın?",
  suggestSwitch: "Bu soru {bot} asistanının konusu, geçelim mi?",
  switchBot: "Geç",
  askPlaceholder: "Ne sormak istiyorsun?",
  send: "Gönder",
  stop: "Durdur",
  searching: "Kaynaklar taranıyor…",
  answering: "yanıtlıyor",
  change: "değiştir",
  counter: "{n}/1000",
  sources: "Kaynaklar",
  sourceBadge: "Kaynak {n}: {title}",
  openOriginal: "Orijinal sayfayı aç",
  close: "Kapat",
  closeChat: "Sohbeti kapat",
  degraded: "Şu an cevap oluşturamıyorum, ilgili kaynaklar:",
  piiMasked: "Mesajınızdaki kişisel bilgileri gizledik; lütfen paylaşmayın.",
  helpful: "Faydalı",
  notHelpful: "Faydalı değil",
  feedbackThanks: "Geri bildiriminiz için teşekkürler.",
  feedbackReason: "Ne eksikti?",
  reasonWrong: "Yanlış",
  reasonIncomplete: "Eksik",
  reasonIrrelevant: "Alakasız",
  reasonOutdated: "Güncel değil",
  reasonOther: "Diğer",
  feedbackComment: "Kısa yorum (isteğe bağlı)",
  feedbackSend: "Gönder",
  remaining: "Kalan soru hakkı: {n}",
  exhausted: "Soru hakkınız doldu, {time} yenilenir.",
  exhaustedSoon: "Soru hakkınız doldu, kısa süre sonra yenilenir.",
  menu: "Menü",
  deleteConversation: "Bu konuşmayı sil",
  deleteConfirm: "Silmeyi onayla",
  deleteCancel: "Vazgeç",
  deleted: "Konuşma silindi.",
  language: "English",
  humanCheck: "Devam etmek için doğrulamayı tamamlayın.",
  errorGeneric: "Bir sorun oluştu, lütfen tekrar deneyin.",
  errorBusy: "Bir önceki cevap hâlâ yazılıyor; birazdan tekrar deneyin.",
  errorRate: "Çok hızlı soru soruyorsunuz; biraz bekleyin.",
  errorUnavailable: "Sohbet şu an kullanılamıyor.",
  errorKey: "Bu sohbet bağlantısı geçerli değil.",
  errorTimeout: "Cevap zamanında tamamlanamadı.",
  errorIncomplete: "Bağlantı kesildi; cevap eksik kalmış olabilir. Lütfen tekrar sorun.",
  errorOrigin: "Bu sohbet bu sayfadan açılamıyor.",
  errorHumanCheck: "Doğrulama tamamlanamadı; lütfen tekrar deneyin.",
  interrupted: "Cevap durduruldu.",
  you: "Siz",
  bot: "Asistan",
};

export type Messages = typeof tr;

export const en: Messages = {
  title: "Chat",
  loading: "Loading…",
  privacyNote: "Your questions are processed with personal data masked and kept for at most 90 days.",
  privacyLink: "Privacy notice",
  chooseBot: "Which assistant would you like to talk to?",
  chooseBotFirst: "Please choose an assistant above first.",
  routeHint: "Choose an assistant or just type your question; we will find the right one.",
  chooseForQuestion: "Which assistant should answer this question?",
  suggestSwitch: "This question is for the {bot} assistant. Switch to it?",
  switchBot: "Switch",
  askPlaceholder: "What would you like to ask?",
  send: "Send",
  stop: "Stop",
  searching: "Searching the sources…",
  answering: "is answering",
  change: "change",
  counter: "{n}/1000",
  sources: "Sources",
  sourceBadge: "Source {n}: {title}",
  openOriginal: "Open the original page",
  close: "Close",
  closeChat: "Close chat",
  degraded: "I can't write an answer right now; related sources:",
  piiMasked: "We hid the personal details in your message; please don't share them.",
  helpful: "Helpful",
  notHelpful: "Not helpful",
  feedbackThanks: "Thank you for your feedback.",
  feedbackReason: "What was missing?",
  reasonWrong: "Wrong",
  reasonIncomplete: "Incomplete",
  reasonIrrelevant: "Irrelevant",
  reasonOutdated: "Out of date",
  reasonOther: "Other",
  feedbackComment: "Short comment (optional)",
  feedbackSend: "Send",
  remaining: "Questions left: {n}",
  exhausted: "You have used your questions; they renew at {time}.",
  exhaustedSoon: "You have used your questions; they renew shortly.",
  menu: "Menu",
  deleteConversation: "Delete this conversation",
  deleteConfirm: "Confirm deletion",
  deleteCancel: "Cancel",
  deleted: "The conversation was deleted.",
  language: "Türkçe",
  humanCheck: "Complete the check to continue.",
  errorGeneric: "Something went wrong, please try again.",
  errorBusy: "The previous answer is still being written; try again in a moment.",
  errorRate: "You are asking too fast; please wait a little.",
  errorUnavailable: "The chat is not available right now.",
  errorKey: "This chat link is not valid.",
  errorTimeout: "The answer could not be finished in time.",
  errorIncomplete: "The connection dropped; the answer may be incomplete. Please ask again.",
  errorOrigin: "This chat cannot be opened from this page.",
  errorHumanCheck: "The check could not be completed; please try again.",
  interrupted: "The answer was stopped.",
  you: "You",
  bot: "Assistant",
};

export type Lang = "tr" | "en";

export function messages(lang: Lang): Messages {
  return lang === "en" ? en : tr;
}

export function format(template: string, values: Record<string, string | number>): string {
  return template.replace(/\{(\w+)\}/g, (whole, key: string) => (key in values ? String(values[key]) : whole));
}

/** The page language: `?lang=`, then the browser's, then the widget's default. */
export function pickLanguage(query: string | null, browser: readonly string[], fallback: Lang, offered: readonly string[]): Lang {
  const ok = (code: string | null | undefined): code is Lang => (code === "tr" || code === "en") && (offered.length === 0 || offered.includes(code));
  if (ok(query)) return query;
  for (const tag of browser) {
    const code = tag.toLowerCase().split("-")[0];
    if (ok(code)) return code;
  }
  if (ok(fallback)) return fallback;
  return offered.includes("en") && !offered.includes("tr") ? "en" : "tr";
}
