// Every text the panel shows, in Turkish and English (Spec 05, frontend rules).
export type Lang = "tr" | "en";

const tr = {
  appName: "justbot yönetim paneli",
  skipToContent: "İçeriğe geç",
  language: "Dil",
  loading: "Yükleniyor…",
  networkError: "Sunucuya ulaşılamadı. Bağlantınızı kontrol edip yeniden deneyin.",
  unexpectedError: "Beklenmeyen bir hata oluştu.",
  retryAfter: (s: number) => `${s} saniye sonra yeniden deneyin.`,
  retry: "Yeniden dene",
  // sign-in
  signInTitle: "Giriş yap",
  email: "E-posta",
  password: "Parola",
  signIn: "Giriş yap",
  emailRequired: "E-posta adresinizi yazın.",
  passwordRequired: "Parolanızı yazın.",
  tooLong: "Bu alan çok uzun.",
  // mfa
  verifyTitle: "İki adımlı doğrulama",
  verifyIntro: "Doğrulama uygulamanızdaki 6 haneli kodu yazın.",
  code: "Doğrulama kodu",
  codeFormat: "Kod 6 rakamdan oluşur.",
  verify: "Doğrula",
  useRecovery: "Kurtarma kodu kullan",
  useTotp: "Doğrulama kodu kullan",
  recoveryCode: "Kurtarma kodu",
  recoveryRequired: "Kurtarma kodunu yazın.",
  recoveryLeft: (n: number) => `Kalan kurtarma kodu: ${n}. Azaldıysa yenilerini oluşturun.`,
  continue: "Devam et",
  startOver: "Baştan başla",
  pendingElsewhere: "Bu tarayıcıda yarım kalmış bir giriş var; başka bir sekmede ikinci adımı tamamlıyor olabilirsiniz. Orada bitirip yeniden deneyin ya da girişe baştan başlayın.",
  enrollTitle: "İki adımlı doğrulamayı kur",
  enrollIntro: "Paneli kullanmadan önce bir doğrulama uygulaması (ör. Google Authenticator, Aegis) bağlamanız gerekiyor.",
  enrollStep1: "Uygulamaya bu anahtarı ekleyin (zamana dayalı, 6 hane, 30 saniye):",
  secretKey: "Gizli anahtar",
  enrollUri: "Bağlantıyı destekleyen uygulamalar için:",
  enrollStep2: "Uygulamanın gösterdiği kodu yazın:",
  recoveryTitle: "Kurtarma kodlarınız",
  recoveryIntro: "Telefonunuza erişemezseniz bu kodlarla giriş yapabilirsiniz. Her kod bir kez kullanılır ve yalnız şimdi gösteriliyor.",
  recoverySaved: "Kodları güvenli bir yere kaydettim.",
  // shell
  signOut: "Çıkış yap",
  institution: "Kurum",
  noInstitution: "Henüz bir kuruma üye değilsiniz. Kurum yöneticinizden davet isteyin.",
  navigation: "Ana menü",
  overview: "Genel bakış",
  mySessions: "Oturumlarım",
  notFound: "Sayfa bulunamadı.",
  backHome: "Ana sayfaya dön",
  role: { owner: "Sahip", editor: "Editör", viewer: "İzleyici" } as Record<"owner" | "editor" | "viewer", string>,
  status: { pending: "Onay bekliyor", active: "Etkin", suspended: "Askıda" } as Record<"pending" | "active" | "suspended", string>,
  yourRole: "Rolünüz",
  institutionStatus: "Kurum durumu",
  overviewSoon: "Gösterge paneli ve diğer ekranlar sırayla ekleniyor.",
  // sessions
  sessionsTitle: "Oturumlarım",
  sessionsIntro: "Hesabınızın açık olduğu cihazlar. Tanımadığınız bir oturumu kapatın.",
  device: "Cihaz",
  unknownDevice: "Bilinmeyen cihaz",
  started: "Başladı",
  lastUsed: "Son kullanım",
  thisDevice: "Bu cihaz",
  endSession: "Oturumu kapat",
  endOthers: "Diğer tüm oturumları kapat",
  endAll: "Her yerden çıkış yap",
  sessionEnded: "Oturum kapatıldı.",
  othersEnded: "Diğer oturumlar kapatıldı.",
  // step-up
  stepUpTitle: "Kimliğinizi yeniden doğrulayın",
  stepUpIntro: "Bu işlem için doğrulama uygulamanızdaki güncel kodu yazın.",
  cancel: "Vazgeç",
};

export type Messages = typeof tr;

const en: Messages = {
  appName: "justbot admin panel",
  skipToContent: "Skip to content",
  language: "Language",
  loading: "Loading…",
  networkError: "Could not reach the server. Check your connection and try again.",
  unexpectedError: "Something unexpected went wrong.",
  retryAfter: (s: number) => `Try again in ${s} seconds.`,
  retry: "Try again",
  signInTitle: "Sign in",
  email: "E-mail",
  password: "Password",
  signIn: "Sign in",
  emailRequired: "Enter your e-mail address.",
  passwordRequired: "Enter your password.",
  tooLong: "This field is too long.",
  verifyTitle: "Two-step verification",
  verifyIntro: "Enter the 6-digit code from your authenticator app.",
  code: "Verification code",
  codeFormat: "The code is 6 digits.",
  verify: "Verify",
  useRecovery: "Use a recovery code",
  useTotp: "Use a verification code",
  recoveryCode: "Recovery code",
  recoveryRequired: "Enter a recovery code.",
  recoveryLeft: (n: number) => `Recovery codes left: ${n}. Create new ones if they run low.`,
  continue: "Continue",
  startOver: "Start over",
  pendingElsewhere: "This browser has a sign-in waiting for its second step, perhaps in another tab. Finish it there and try again, or start signing in over.",
  enrollTitle: "Set up two-step verification",
  enrollIntro: "Before using the panel you need to link an authenticator app (for example Google Authenticator or Aegis).",
  enrollStep1: "Add this key to the app (time-based, 6 digits, 30 seconds):",
  secretKey: "Secret key",
  enrollUri: "For apps that accept a link:",
  enrollStep2: "Enter the code the app shows:",
  recoveryTitle: "Your recovery codes",
  recoveryIntro: "If you lose your phone you can sign in with these codes. Each works once, and they are shown only now.",
  recoverySaved: "I have saved the codes somewhere safe.",
  signOut: "Sign out",
  institution: "Institution",
  noInstitution: "You are not a member of any institution yet. Ask your institution's admin for an invitation.",
  navigation: "Main menu",
  overview: "Overview",
  mySessions: "My sessions",
  notFound: "Page not found.",
  backHome: "Back to the start page",
  role: { owner: "Owner", editor: "Editor", viewer: "Viewer" },
  status: { pending: "Awaiting approval", active: "Active", suspended: "Suspended" },
  yourRole: "Your role",
  institutionStatus: "Institution status",
  overviewSoon: "The dashboard and the other screens are being added one by one.",
  sessionsTitle: "My sessions",
  sessionsIntro: "Devices your account is signed in on. End any session you do not recognise.",
  device: "Device",
  unknownDevice: "Unknown device",
  started: "Started",
  lastUsed: "Last used",
  thisDevice: "This device",
  endSession: "End session",
  endOthers: "End all other sessions",
  endAll: "Sign out everywhere",
  sessionEnded: "The session was ended.",
  othersEnded: "The other sessions were ended.",
  stepUpTitle: "Confirm it's you",
  stepUpIntro: "This action needs the current code from your authenticator app.",
  cancel: "Cancel",
};

export const messages: Record<Lang, Messages> = { tr, en };

const STORAGE_KEY = "jb-panel-lang";

/** The saved choice, else the browser's first language we have, else Turkish. */
export function initialLang(storage: Pick<Storage, "getItem"> | null, languages: readonly string[]): Lang {
  const saved = read(storage);
  if (saved === "tr" || saved === "en") return saved;
  for (const tag of languages) {
    const base = tag.toLowerCase().split("-")[0];
    if (base === "tr" || base === "en") return base;
  }
  return "tr";
}

function read(storage: Pick<Storage, "getItem"> | null): string | null {
  try {
    return storage?.getItem(STORAGE_KEY) ?? null;
  } catch {
    return null; // storage may be blocked; the choice just is not remembered
  }
}

export function saveLang(storage: Pick<Storage, "setItem"> | null, lang: Lang): void {
  try {
    storage?.setItem(STORAGE_KEY, lang);
  } catch {
    // not remembered; the panel still switches
  }
}
