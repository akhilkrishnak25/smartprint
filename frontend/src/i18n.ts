export type LanguageCode = 'en' | 'hi';

export const LANGUAGES: Array<{ code: LanguageCode; label: string }> = [
  { code: 'en', label: 'English' },
  { code: 'hi', label: 'हिन्दी (Hindi)' },
];

const STRINGS: Record<LanguageCode, Record<string, string>> = {
  en: {
    welcomeHeading: 'WELCOME TO SMART PRINTING',
    welcomeSub: 'Print your documents quickly, privately, and easily.',
    uploadCta: 'UPLOAD DOCUMENT',
    supportedFormats: 'Supported formats',
    startingFrom: 'Starting from',
    perPage: 'per page',
    printerStatus: 'Printer status',
    helpTitle: 'Help & Instructions',
    step1: 'Upload your PDF, image, or Office document',
    step2: 'Inspect alignment & select pages to print',
    step3: 'Choose color, paper size & copies',
    step4: 'Pay securely & collect your printout',
    privacyBanner: 'Your documents are automatically deleted right after printing.',
  },
  hi: {
    welcomeHeading: 'स्मार्ट प्रिंटिंग में आपका स्वागत है',
    welcomeSub: 'अपने दस्तावेज़ तेज़ी से, सुरक्षित रूप से और आसानी से प्रिंट करें।',
    uploadCta: 'दस्तावेज़ अपलोड करें',
    supportedFormats: 'समर्थित फ़ाइलें',
    startingFrom: 'शुरुआती कीमत',
    perPage: 'प्रति पृष्ठ',
    printerStatus: 'प्रिंटर स्थिति',
    helpTitle: 'सहायता और निर्देश',
    step1: 'अपना PDF, फ़ोटो या Office दस्तावेज़ अपलोड करें',
    step2: 'अलाइनमेंट जांचें और प्रिंट करने के लिए पेज चुनें',
    step3: 'रंग, पेपर आकार और प्रतियाँ चुनें',
    step4: 'भुगतान करें और अपना प्रिंटआउट प्राप्त करें',
    privacyBanner: 'प्रिंटिंग के बाद आपके दस्तावेज़ स्वतः हटा दिए जाते हैं।',
  },
};

export function t(lang: LanguageCode, key: string): string {
  return STRINGS[lang]?.[key] || STRINGS.en[key] || key;
}
