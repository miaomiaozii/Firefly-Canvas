(() => {
  const defaults = {theme:'light', language:'zh', autosave_interval_minutes:20};
  let current = {...defaults};
  let loadPromise = null;
  async function applyGlobalPreferences(){
    if(loadPromise) return loadPromise;
    loadPromise = (async () => {
      let serverTheme;
      try {
        const response = await fetch('/api/global-settings/preferences', {cache:'no-store'});
        if(response.ok){
          const {preferences, theme_saved} = await response.json();
          current = {...defaults, ...preferences};
          if(theme_saved !== false && ['light', 'dark'].includes(preferences?.theme)) serverTheme = preferences.theme;
        }
      } catch(error) {
        // #348: a background read failure should not interrupt the usable page.
        console.warn('[global-preferences] 读取全局偏好失败，保留浏览器主题', error);
      }
      // #602: retain the previous server precedence only for an explicitly saved theme.
      if(serverTheme) window.StudioTheme?.set(serverTheme);
      current.theme = window.StudioTheme?.getApplied?.() || serverTheme || defaults.theme;
      // #365：界面语言只剩中文。不管后端戒坏值、也不管 localStorage 里存的旧 'en'，
      // 这里一律当 zh 算，下一行写回 localStorage 就把老用户的英文偏好迁掉了。
      current.language = 'zh';
      const interval = Number.parseInt(current.autosave_interval_minutes, 10);
      current.autosave_interval_minutes = Number.isInteger(interval) && interval >= 1 && interval <= 240 ? interval : defaults.autosave_interval_minutes;
      localStorage.setItem('studio_lang', current.language);
      window.StudioI18n?.set(current.language);
      return {...current};
    })();
    return loadPromise;
  }
  window.applyGlobalPreferences = applyGlobalPreferences;
  window.FireflyGlobalPreferences = {load: applyGlobalPreferences, get: () => ({...current})};
  applyGlobalPreferences();
})();
