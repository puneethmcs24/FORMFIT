import React, { useEffect } from "react";
import { View, ActivityIndicator, Text } from "react-native";
import { Redirect, useLocalSearchParams } from "expo-router";
import { useAuth } from "@/src/auth";
import { CosmicBackground } from "@/src/ui";
import { colors } from "@/src/theme";

export default function AuthCallback() {
  const { session_id } = useLocalSearchParams<{ session_id?: string }>();
  const { user, googleLogin } = useAuth();

  useEffect(() => {
    if (session_id && !user) {
      googleLogin(String(session_id)).catch(() => {});
    }
  }, [session_id, user, googleLogin]);

  if (user) {
    return <Redirect href="/" />;
  }

  return (
    <CosmicBackground>
      <View style={{ flex: 1, alignItems: "center", justifyContent: "center", gap: 12 }}>
        <ActivityIndicator size="large" color={colors.cyan} />
        <Text style={{ color: colors.textDim, fontSize: 15 }}>Signing you in...</Text>
      </View>
    </CosmicBackground>
  );
}
